"""Fixed Slurm-over-OpenSSH transport for VASP job administration.

The adapter never invokes a local shell: ``ssh`` receives a pre-built argv and a
single remote command string.  Remote work is limited to one fixed POSIX ``sh``
program per operation, with every value delivered as a positional parameter
quoted by :func:`shlex.join`.  No model-supplied host, command, option or
arbitrary path reaches the local or the remote shell.

Submission, receipt recovery, state queries and result reads are deliberately
separate.  A lost SSH reply never means "not submitted" and is never retried
here: the caller keeps an unknown state and may only inspect the remote receipt
with :meth:`SlurmSSH.recover`.

Scheduler reads are bound to the cluster saved in the submit receipt.  A named
cluster is passed to both reads; without one, only the login node's local
cluster is queried.  A missing record on the bound cluster is never resolved by
falling back to another cluster.
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import shlex
import subprocess
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from dft_workbench.core.errors import WorkbenchError

COMPUTE_SSH_FAILED = "COMPUTE_SSH_FAILED"
COMPUTE_RESULT_INVALID = "COMPUTE_RESULT_INVALID"

_SSH_FAILED_MESSAGE = "The SSH transport failed; remote acceptance is unknown."
_RESULT_INVALID_MESSAGE = "The remote Slurm response was invalid."
_ARGUMENT_MESSAGE = "The Slurm SSH request is invalid."
_PROFILE_MESSAGE = "The Slurm SSH profile is invalid."

RESULT_BASENAMES = frozenset(
    {
        "INCAR",
        "POSCAR",
        "KPOINTS",
        "CONTCAR",
        "OUTCAR",
        "OSZICAR",
        "vasprun.xml",
        "DOSCAR",
        "EIGENVAL",
        "PROCAR",
    }
)

_MAX_SCRIPT_BYTES = 1024 * 1024
_MAX_OPERATION_BYTES = 8 * 1024
_FETCH_HEADER_ALLOWANCE = 64 * 1024
_MAX_FETCH_BYTES = 512 * 1024 * 1024
_MAX_STDERR_BYTES = 64 * 1024
_MAX_PROFILE_TIMEOUT = 7200

_RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
_JOB_ID_RE = re.compile(r"^[0-9]{1,20}$")
_CLUSTER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
_STATE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]{0,39}$")
_EXIT_CODE_RE = re.compile(r"^[0-9]{1,10}:[0-9]{1,10}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_QUEUE_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}")

# JobArrayId is the qualified ID from %i, including array and heterogeneous offsets.
_QUEUE_FORMAT = (
    "JobArrayId:0|,State:0|,UserName:0|,SubmitTime:0|,EligibleTime:0|,"
    "StartTime:0|,Reason:0|,Name:0|end"
)
_PENDING_FIELDS = {"queue_reason", "submitted_at", "eligible_at", "estimated_start_at"}
# Slurm's Reason field can also contain site-provided text. Only pass these
# scheduler codes across the transport. See https://slurm.schedmd.com/job_reason_codes.html
_PENDING_REASONS = frozenset(
    {
        "AccountingPolicy", "AssocGrpCpuLimit", "AssocGrpJobsLimit", "BadConstraints",
        "BeginTime", "Dependency", "DependencyNeverSatisfied", "InvalidAccount", "InvalidQOS",
        "JobHeldAdmin", "JobHeldUser", "Licenses", "MaxJobsPerAccount", "MaxMemPerLimit",
        "PartitionCpuLimit", "PartitionDown", "PartitionInactive", "PartitionNodeLimit", "PartitionTimeLimit",
        "Priority", "QOSGrpCpuLimit", "QOSGrpJobsLimit", "QOSGrpMemLimit", "QOSJobLimit",
        "QOSMaxJobsPerUserLimit", "QOSResourceLimit", "QOSTimeLimit", "ReqNodeNotAvail",
        "Reservation", "ReservationDeleted", "Resources",
    }
)

_CHECK_INPUTS = ("INCAR", "POSCAR", "KPOINTS", "POTCAR")
_CHECK_FIELDS = (
    "run_root", "input_dir", *_CHECK_INPUTS, "vasp_executable", "bash", "sha256sum",
    "sbatch", "srun", "partition_up", "queue_query", "accounting_query",
)
_CHECK_OUTCOMES = {"ok", "failed"}

# SPECIAL_EXIT is a Slurm job flag equivalent to REQUEUED, not a terminal
# state; mapping it to queued keeps result fetching locked until accounting
# records a real terminal state.  See
# https://slurm.schedmd.com/job_state_codes.html
_QUEUED_STATES = frozenset({"PENDING", "REQUEUED", "REQUEUE_FED", "REQUEUE_HOLD", "SPECIAL_EXIT"})
_ACTIVE_STATES = frozenset(
    {"RUNNING", "CONFIGURING", "COMPLETING", "SUSPENDED", "RESIZING", "SIGNALING", "STAGE_OUT", "STOPPED"}
)
_FAILED_STATES = frozenset(
    {"FAILED", "CANCELLED", "TIMEOUT", "NODE_FAIL", "BOOT_FAIL", "DEADLINE", "OUT_OF_MEMORY", "REVOKED"}
)

# ---------------------------------------------------------------------------
# Fixed remote POSIX sh programs.  Values always arrive as positional
# parameters; the programs below never interpolate caller text into code.


_CHECK_REMOTE = r"""set -eu
LC_ALL=C
export LC_ALL
unset SLURM_CLUSTERS SINFO_ALL SINFO_FEDERATION SQUEUE_FEDERATION SQUEUE_SIBLING SACCT_FEDERATION
root=$1
input=$2
vasp=$3
partition=$4
login_user=$5

physical_directory() {
    actual=$(cd "$1" && pwd -P) && [ "$actual" = "$1" ]
}

writable_directory() {
    physical_directory "$1" && [ -w "$1" ]
}

readable_input() {
    [ ! -L "$1" ] && [ -f "$1" ] && [ -r "$1" ]
}

executable_file() {
    [ -f "$1" ] && [ -x "$1" ]
}

partition_up() {
    rows=$(sinfo --local --noheader --partition="$partition" --format='%R|%a') &&
        printf '%s\n' "$rows" | grep -Fxq -- "$partition|up"
}

check() {
    key=$1
    shift
    if "$@" >/dev/null 2>&1; then
        printf '%s=ok\n' "$key"
    else
        printf '%s=failed\n' "$key"
    fi
}

printf 'DFTW-SLURM-CHECK-1\nstatus=ok\n'
check run_root writable_directory "$root"
if physical_directory "$input" 2>/dev/null; then
    printf 'input_dir=ok\n'
    for name in INCAR POSCAR KPOINTS POTCAR; do
        check "$name" readable_input "$input/$name"
    done
else
    printf 'input_dir=failed\nINCAR=skipped\nPOSCAR=skipped\nKPOINTS=skipped\nPOTCAR=skipped\n'
fi
check vasp_executable executable_file "$vasp"
check bash executable_file /bin/bash
check sha256sum command -v sha256sum
check sbatch command -v sbatch
check srun command -v srun
check partition_up partition_up
check queue_query squeue --local --noheader --user="$login_user" --format='%i'
check accounting_query sacct --local --noheader --allocations --user="$login_user" --starttime=now --format=JobIDRaw
"""


_COMMON_REMOTE = r"""set -eu
LC_ALL=C
export LC_ALL
umask 077
unset SLURM_CLUSTERS SACCT_FEDERATION SQUEUE_FEDERATION SQUEUE_SIBLING
root=$1
run=$2
marker=$3
shift 3

fail() {
    printf 'DFTW-SLURM-%s\nstatus=failed\nreason=%s\n' "$marker" "$1"
    exit 0
}

validate_run() {
    case "$run" in
        ''|*[!0-9a-f]*) fail run_invalid ;;
    esac
    if [ ${#run} -ne 32 ]; then fail run_invalid; fi
}

require_root() {
    case "$root" in
        /*) ;;
        *) fail root_invalid ;;
    esac
    if [ "$root" = "/" ]; then fail root_invalid; fi
    case "$root" in
        */) fail root_invalid ;;
    esac
    if ! root_phys=$(cd "$root" 2>/dev/null && pwd -P); then
        fail root_missing
    fi
    if [ "$root_phys" != "$root" ]; then fail root_mismatch; fi
    rundir="$root/$run"
    if [ -L "$rundir" ]; then fail run_invalid; fi
    if [ -e "$rundir" ] && [ ! -d "$rundir" ]; then fail run_invalid; fi
    if [ -d "$rundir" ]; then
        if ! rundir_phys=$(cd "$rundir" 2>/dev/null && pwd -P); then fail run_mismatch; fi
        if [ "$rundir_phys" != "$rundir" ]; then fail run_mismatch; fi
    fi
}

require_receipt() {
    receipt_file="$rundir/submit.receipt"
    if [ -L "$receipt_file" ]; then fail receipt_invalid; fi
    if [ ! -f "$receipt_file" ]; then return 1; fi
    receipt_size=$(wc -c < "$receipt_file" 2>/dev/null | tr -d ' ')
    case "$receipt_size" in
        ''|*[!0-9]*) fail receipt_invalid ;;
    esac
    if [ "$receipt_size" -gt 4096 ]; then fail receipt_invalid; fi
    receipt_lines=0
    r_run=''
    r_job=''
    r_cluster=''
    while IFS= read -r line || [ -n "$line" ]; do
        receipt_lines=$((receipt_lines + 1))
        case "$receipt_lines" in
            1) if [ "$line" != "DFTW-SLURM-RECEIPT-1" ]; then fail receipt_invalid; fi ;;
            2) case "$line" in run_id=*) r_run=${line#run_id=} ;; *) fail receipt_invalid ;; esac ;;
            3) case "$line" in job_id=*) r_job=${line#job_id=} ;; *) fail receipt_invalid ;; esac ;;
            4) case "$line" in cluster=*) r_cluster=${line#cluster=} ;; *) fail receipt_invalid ;; esac ;;
            *) fail receipt_invalid ;;
        esac
    done < "$receipt_file"
    if [ "$receipt_lines" -ne 4 ]; then fail receipt_invalid; fi
    if [ "$r_run" != "$run" ]; then fail receipt_invalid; fi
    case "$r_job" in
        ''|*[!0-9]*) fail receipt_invalid ;;
    esac
    if [ ${#r_job} -gt 20 ]; then fail receipt_invalid; fi
    case "$r_cluster" in
        '') ;;
        [!A-Za-z0-9]*|*[!A-Za-z0-9._-]*) fail receipt_invalid ;;
    esac
    if [ ${#r_cluster} -gt 64 ]; then fail receipt_invalid; fi
    case "$r_cluster" in
        [aA][lL][lL]) fail receipt_invalid ;;
    esac
    return 0
}

validate_job_id() {
    case "$1" in
        ''|*[!0-9]*) fail job_invalid ;;
    esac
    if [ ${#1} -gt 20 ]; then fail job_invalid; fi
}

validate_cluster() {
    case "$1" in
        '') return 0 ;;
        [!A-Za-z0-9]*|*[!A-Za-z0-9._-]*) fail cluster_invalid ;;
    esac
    if [ ${#1} -gt 64 ]; then fail cluster_invalid; fi
    case "$1" in
        [aA][lL][lL]) fail cluster_invalid ;;
    esac
}

trim_spaces() {
    trimmed=${1#"${1%%[! ]*}"}
    trimmed=${trimmed%"${trimmed##*[! ]}"}
}
"""


_SUBMIT_REMOTE = (
    _COMMON_REMOTE
    + r"""
validate_run
require_root
input=$1
expected_script_sha=$2
if [ "$input" = "$root" ]; then fail input_not_separate; fi
case "$input" in
    "$root"/*) fail input_not_separate ;;
esac
case "$root" in
    "$input"/*) fail input_not_separate ;;
esac
case "$input" in
    /*) ;;
    *) fail input_invalid ;;
esac
case "$input" in
    */) fail input_invalid ;;
esac
if ! input_phys=$(cd "$input" 2>/dev/null && pwd -P); then
    fail input_missing
fi
if [ "$input_phys" != "$input" ]; then fail input_mismatch; fi
case "$expected_script_sha" in
    ''|*[!0-9a-f]*) fail script_hash_invalid ;;
esac
if [ ${#expected_script_sha} -ne 64 ]; then fail script_hash_invalid; fi

if ! mkdir "$rundir" 2>/dev/null; then
    fail run_exists
fi

for input_name in INCAR POSCAR KPOINTS; do
    source_file="$input/$input_name"
    if [ -L "$source_file" ] || [ ! -f "$source_file" ]; then fail input_file_invalid; fi
    if ! cp "$source_file" "$rundir/$input_name" 2>/dev/null; then fail input_copy_failed; fi
done
source_file="$input/POTCAR"
if [ -L "$source_file" ] || [ ! -f "$source_file" ]; then fail potcar_invalid; fi
if ! ln -s "$source_file" "$rundir/POTCAR" 2>/dev/null; then fail potcar_link_failed; fi
if [ ! -e "$rundir/POTCAR" ]; then fail potcar_link_failed; fi

if ! cat > "$rundir/job.sh"; then fail script_write_failed; fi
if ! script_sha_line=$(sha256sum "$rundir/job.sh" 2>/dev/null); then fail script_hash_failed; fi
script_sha=${script_sha_line%% *}
if [ "$script_sha" != "$expected_script_sha" ]; then fail script_hash_mismatch; fi
if ! chmod 600 "$rundir/job.sh" 2>/dev/null; then fail script_write_failed; fi
if ! cd "$rundir" 2>/dev/null; then fail chdir_failed; fi

if ! env_output=$(env 2>/dev/null); then fail env_failed; fi
if ! sbatch_vars=$(printf '%s\n' "$env_output" | sed -n 's/^\(SBATCH_[A-Za-z0-9_]*\)=.*/\1/p' 2>/dev/null); then
    fail env_failed
fi
while IFS= read -r sbatch_var; do
    if [ -n "$sbatch_var" ]; then unset "$sbatch_var"; fi
done <<EOF
$sbatch_vars
EOF

if ! submit_output=$(sbatch --parsable --no-requeue --job-name="dftw-$run" ./job.sh 2>/dev/null); then
    fail sbatch_failed
fi

job_id=${submit_output%%;*}
cluster=''
case "$submit_output" in
    *';'*) cluster=${submit_output#*;} ;;
esac
case "$job_id" in
    ''|*[!0-9]*) fail receipt_invalid ;;
esac
if [ ${#job_id} -gt 20 ]; then fail receipt_invalid; fi
case "$cluster" in
    *';'*) fail receipt_invalid ;;
esac
if [ -n "$cluster" ]; then
    case "$cluster" in
        [!A-Za-z0-9]*|*[!A-Za-z0-9._-]*) fail receipt_invalid ;;
    esac
    if [ ${#cluster} -gt 64 ]; then fail receipt_invalid; fi
    case "$cluster" in
        [aA][lL][lL]) fail receipt_invalid ;;
    esac
fi

receipt_tmp="$rundir/.submit.receipt.tmp"
{
    printf 'DFTW-SLURM-RECEIPT-1\n'
    printf 'run_id=%s\n' "$run"
    printf 'job_id=%s\n' "$job_id"
    printf 'cluster=%s\n' "$cluster"
} > "$receipt_tmp" 2>/dev/null || fail receipt_write_failed
if ! mv "$receipt_tmp" "$rundir/submit.receipt" 2>/dev/null; then fail receipt_write_failed; fi
printf 'DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id=%s\ncluster=%s\n' "$job_id" "$cluster"
"""
)


_RECOVER_REMOTE = (
    _COMMON_REMOTE
    + r"""
validate_run
require_root
if [ ! -d "$rundir" ]; then
    printf 'DFTW-SLURM-RECOVER-1\nstatus=none\n'
    exit 0
fi
if ! require_receipt; then
    printf 'DFTW-SLURM-RECOVER-1\nstatus=none\n'
    exit 0
fi
printf 'DFTW-SLURM-RECOVER-1\nstatus=ok\njob_id=%s\ncluster=%s\n' "$r_job" "$r_cluster"
"""
)


_STATUS_REMOTE = (
    _COMMON_REMOTE
    + r"""
validate_run
require_root
job_id=$1
cluster=$2
validate_job_id "$job_id"
validate_cluster "$cluster"

if [ ! -d "$rundir" ]; then
    printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=none\nstate=\nexit_code=\n'
    exit 0
fi
if ! require_receipt; then
    printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=none\nstate=\nexit_code=\n'
    exit 0
fi
if [ "$r_job" != "$job_id" ]; then fail receipt_mismatch; fi
if [ "$r_cluster" != "$cluster" ]; then fail receipt_mismatch; fi

scope=--local
[ -z "$cluster" ] || scope="--clusters=$cluster"
name="dftw-$run"
if ! me=$(id -un 2>/dev/null); then fail user_unknown; fi

if ! queue_output=$(TZ=UTC SLURM_TIME_FORMAT=standard squeue --noheader "$scope" --jobs="$job_id" \
    --Format='@QUEUE_FORMAT@' 2>/dev/null); then
    queue_output=''
fi
queue_main=0
queue_foreign=0
queue_state=''
while IFS='|' read -r q_id q_state q_user q_submit q_eligible q_start q_reason q_name; do
    if [ -z "$q_id$q_name" ] && [ -z "$queue_output" ]; then continue; fi
    if [ "$q_id" = "$job_id" ]; then
        # The complete name is last, with a suffix that also binds its end.
        if [ "$q_user" = "$me" ] && [ "$q_name" = "$name|end" ]; then
            queue_main=$((queue_main + 1))
            queue_state=$q_state
            queue_submit=$q_submit
            queue_eligible=$q_eligible
            queue_start=$q_start
            queue_reason=$q_reason
        else
            queue_foreign=$((queue_foreign + 1))
        fi
    else
        queue_foreign=$((queue_foreign + 1))
    fi
done <<EOF
$queue_output
EOF
if [ "$queue_main" -eq 1 ] && [ "$queue_foreign" -eq 0 ]; then
    queue_state_check=$(printf '%s' "$queue_state" | tr -d ' ') || fail state_invalid
    case "$queue_state_check" in
        ''|*[!A-Za-z0-9_]*) fail state_invalid ;;
    esac
    # A terminal queue row still defers to accounting; SPECIAL_EXIT is not
    # terminal.
    queue_terminal=0
    case "${queue_state%% *}" in
        COMPLETED|FAILED|CANCELLED|TIMEOUT|NODE_FAIL|BOOT_FAIL|DEADLINE|OUT_OF_MEMORY|REVOKED)
            queue_terminal=1 ;;
    esac
    if [ "$queue_terminal" -eq 0 ]; then
        printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=queue\nstate=%s\nexit_code=\n' "$queue_state"
        if [ "$queue_state" = 'PENDING' ]; then
            queue_time() {
                case "$1" in
                    [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9])
                        printf '%s' "$1" ;;
                esac
            }
            case "$queue_reason" in
                ReqNodeNotAvail,UnavailableNodes:*) queue_reason=ReqNodeNotAvail ;;
            esac
            case "$queue_reason" in
                @PENDING_REASONS@) ;;
                *) queue_reason='' ;;
            esac
            printf 'queue_reason=%s\nsubmitted_at=%s\neligible_at=%s\nestimated_start_at=%s\n' \
                "$queue_reason" "$(queue_time "$queue_submit")" "$(queue_time "$queue_eligible")" \
                "$(queue_time "$queue_start")"
        fi
        exit 0
    fi
elif [ "$queue_main" -ne 0 ] || [ "$queue_foreign" -ne 0 ]; then
    printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=ambiguous\nstate=\nexit_code=\n'
    exit 0
fi

if start_time=$(date -d '30 days ago' '+%Y-%m-%dT%H:%M:%S' 2>/dev/null); then
    if ! acct_output=$(sacct --noheader --parsable2 "$scope" --starttime="$start_time" --jobs="$job_id" --format='JobIDRaw,State%40,ExitCode,User,JobName%60' 2>/dev/null); then
        fail sacct_failed
    fi
else
    if ! acct_output=$(sacct --noheader --parsable2 "$scope" --jobs="$job_id" --format='JobIDRaw,State%40,ExitCode,User,JobName%60' 2>/dev/null); then
        fail sacct_failed
    fi
fi
acct_main=0
acct_foreign=0
acct_steps=0
acct_state=''
acct_exit=''
while IFS='|' read -r a_id a_state a_exit a_user a_name; do
    a_id=$(printf '%s' "$a_id" | tr -d ' ')
    a_exit=$(printf '%s' "$a_exit" | tr -d ' ')
    a_user=$(printf '%s' "$a_user" | tr -d ' ')
    a_name=$(printf '%s' "$a_name" | tr -d ' ')
    trim_spaces "$a_state"
    a_state=$trimmed
    if [ -z "$a_id" ]; then continue; fi
    if [ "$a_id" = "$job_id" ]; then
        if [ "$a_user" = "$me" ] && [ "$a_name" = "$name" ]; then
            acct_main=$((acct_main + 1))
            acct_state=$a_state
            acct_exit=$a_exit
        else
            acct_foreign=$((acct_foreign + 1))
        fi
    else
        acct_steps=$((acct_steps + 1))
    fi
done <<EOF
$acct_output
EOF
if [ "$acct_main" -eq 1 ] && [ "$acct_foreign" -eq 0 ]; then
    acct_state_check=$(printf '%s' "$acct_state" | tr -d ' ') || fail state_invalid
    case "$acct_state_check" in
        ''|*[!A-Za-z0-9_]*) fail state_invalid ;;
    esac
    case "$acct_exit" in
        ''|*[!0-9:]*) fail exit_invalid ;;
    esac
    case "$acct_exit" in
        *:*:*) fail exit_invalid ;;
    esac
    printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=accounting\nstate=%s\nexit_code=%s\n' "$acct_state" "$acct_exit"
    exit 0
fi
if [ "$acct_main" -ne 0 ] || [ "$acct_foreign" -ne 0 ] || [ "$acct_steps" -ne 0 ]; then
    printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=ambiguous\nstate=\nexit_code=\n'
    exit 0
fi
printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=none\nstate=\nexit_code=\n'
""".replace("@QUEUE_FORMAT@", _QUEUE_FORMAT).replace("@PENDING_REASONS@", "|".join(sorted(_PENDING_REASONS)))
)


_FETCH_REMOTE = (
    _COMMON_REMOTE
    + r"""
validate_run
require_root
name=$1
limit=$2
case "$name" in
    INCAR|POSCAR|KPOINTS|CONTCAR|OUTCAR|OSZICAR|vasprun.xml|DOSCAR|EIGENVAL|PROCAR) ;;
    *) fail name_invalid ;;
esac
case "$limit" in
    ''|*[!0-9]*) fail limit_invalid ;;
esac
if [ ${#limit} -gt 12 ]; then fail limit_invalid; fi

if [ ! -d "$rundir" ]; then
    printf 'DFTW-SLURM-FETCH-1\nstatus=missing\n'
    exit 0
fi
file="$rundir/$name"
if [ -L "$file" ]; then
    printf 'DFTW-SLURM-FETCH-1\nstatus=invalid\n'
    exit 0
fi
if [ ! -e "$file" ]; then
    printf 'DFTW-SLURM-FETCH-1\nstatus=missing\n'
    exit 0
fi
if [ ! -f "$file" ]; then
    printf 'DFTW-SLURM-FETCH-1\nstatus=invalid\n'
    exit 0
fi
file_size=$(wc -c < "$file" 2>/dev/null | tr -d ' ')
case "$file_size" in
    ''|*[!0-9]*) fail stat_failed ;;
esac
if [ "$file_size" -gt "$limit" ]; then
    printf 'DFTW-SLURM-FETCH-1\nstatus=too_large\n'
    exit 0
fi
sha_line=$(sha256sum "$file" 2>/dev/null) || fail sha_failed
file_sha=${sha_line%% *}
case "$file_sha" in
    *[!0-9a-f]*) fail sha_failed ;;
esac
if [ ${#file_sha} -ne 64 ]; then fail sha_failed; fi
printf 'DFTW-SLURM-FETCH-1\nstatus=ok\nsize=%s\nsha256=%s\n--\n' "$file_size" "$file_sha"
if ! cat "$file"; then
    exit 3
fi
"""
)


class SlurmProfile(Protocol):
    """Shape of the trusted configuration entry consumed by :class:`SlurmSSH`."""

    host: str
    user: str
    port: int
    known_hosts: Path
    identity_file: Path | None
    remote_run_root: str
    timeout_seconds: int


@dataclass(frozen=True)
class QueueObservation:
    """The parsed fields from an identity-matched pending queue row."""

    reason: str | None
    submitted_at: datetime | None
    eligible_at: datetime | None
    estimated_start_at: datetime | None

    def summary(self, observed_at: str) -> dict[str, Any]:
        observed = datetime.fromisoformat(observed_at)
        return {
            "reason": self.reason,
            "submitted_at": self.submitted_at.isoformat() if self.submitted_at is not None else None,
            "eligible_at": self.eligible_at.isoformat() if self.eligible_at is not None else None,
            "estimated_start_at": self.estimated_start_at.isoformat() if self.estimated_start_at is not None else None,
            "wait_seconds": _elapsed_seconds(observed, self.submitted_at),
            "eligible_wait_seconds": _elapsed_seconds(observed, self.eligible_at),
        }


def _elapsed_seconds(observed: datetime, start: datetime | None) -> int | None:
    if start is None or start > observed:
        return None
    return int((observed - start).total_seconds())


@dataclass(frozen=True)
class _Settings:
    host: str
    user: str
    port: int
    known_hosts: str
    identity_file: str | None
    remote_run_root: str
    timeout_seconds: int


@dataclass(frozen=True)
class _ProcessResult:
    returncode: int
    stdout: bytes
    stderr_bytes: int


class SlurmSSH:
    """One profile's fixed OpenSSH + Slurm transport.

    ``submit`` is intentionally not idempotent: it creates its remote run
    directory exclusively and never removes or reuses partial state.  Callers
    must treat every exception from ``submit`` as "acceptance unknown" and use
    ``recover`` instead of sending the script again.
    """

    def __init__(self, profile: SlurmProfile) -> None:
        self._settings = _validate_profile(profile)

    # -- public operations -------------------------------------------------

    def check(self, input_dir: str, vasp_executable: str, partition: str) -> dict[str, str]:
        """Read the selected site's prerequisites from the login node."""
        root = self._settings.remote_run_root
        input_path = _validate_remote_path(input_dir, profile_error=True)
        vasp = _validate_remote_path(vasp_executable, profile_error=True)
        if _paths_overlap(root, input_path):
            raise WorkbenchError("CONFIG_INVALID", "The input and run directories must be separate.")
        if not isinstance(partition, str) or not _NAME_RE.fullmatch(partition):
            raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
        keys = {"status", *_CHECK_FIELDS}
        stdout = self._call(
            _CHECK_REMOTE, [root, input_path, vasp, partition, self._settings.user], stdout_limit=_MAX_OPERATION_BYTES
        )
        fields = _parse_fields(stdout, "CHECK", keys)
        _require_exact_keys(fields, keys)
        if fields["status"] != "ok" or fields["input_dir"] not in _CHECK_OUTCOMES:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        input_outcomes = _CHECK_OUTCOMES if fields["input_dir"] == "ok" else {"skipped"}
        for name in _CHECK_FIELDS:
            outcomes = input_outcomes if name in _CHECK_INPUTS else _CHECK_OUTCOMES
            if fields[name] not in outcomes:
                raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        return {name: fields[name] for name in _CHECK_FIELDS}

    def submit(self, run_id: str, input_dir: str, script: bytes) -> dict[str, Any]:
        run = _require_run_id(run_id)
        input_path = _validate_remote_path(input_dir)
        if _paths_overlap(self._settings.remote_run_root, input_path):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
        payload = _require_script(script)
        script_sha = hashlib.sha256(payload).hexdigest()
        stdout = self._call(
            _SUBMIT_REMOTE,
            [self._settings.remote_run_root, run, "SUBMIT", input_path, script_sha],
            payload=payload,
            stdout_limit=_MAX_OPERATION_BYTES,
        )
        fields = _parse_fields(stdout, "SUBMIT", {"status", "job_id", "cluster", "reason"})
        _require_success_or_fail(fields)
        _require_exact_keys(fields, {"status", "job_id", "cluster"})
        job_id = _require_job_id(fields["job_id"])
        cluster = _optional_cluster(fields["cluster"])
        return {"job_id": job_id, "cluster": cluster}

    def recover(self, run_id: str) -> dict[str, Any] | None:
        run = _require_run_id(run_id)
        stdout = self._call(
            _RECOVER_REMOTE,
            [self._settings.remote_run_root, run, "RECOVER"],
            stdout_limit=_MAX_OPERATION_BYTES,
        )
        fields = _parse_fields(stdout, "RECOVER", {"status", "job_id", "cluster", "reason"})
        status = fields["status"]
        if status == "failed":
            _require_failed_shape(fields)
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if status == "none":
            _require_exact_keys(fields, {"status"})
            return None
        if status != "ok":
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        _require_exact_keys(fields, {"status", "job_id", "cluster"})
        return {"job_id": _require_job_id(fields["job_id"]), "cluster": _optional_cluster(fields["cluster"])}

    def status(self, run_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
        run = _require_run_id(run_id)
        job_id, cluster = _require_receipt(receipt)
        stdout = self._call(
            _STATUS_REMOTE,
            [self._settings.remote_run_root, run, "STATUS", job_id, cluster],
            stdout_limit=_MAX_OPERATION_BYTES,
        )
        base_fields = {"status", "source", "state", "exit_code"}
        fields = _parse_fields(stdout, "STATUS", base_fields | _PENDING_FIELDS | {"reason"})
        if fields["status"] == "failed":
            _require_failed_shape(fields)
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if fields["status"] != "ok":
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        has_pending_fields = not _PENDING_FIELDS.isdisjoint(fields)
        _require_exact_keys(fields, base_fields | _PENDING_FIELDS if has_pending_fields else base_fields)
        source = fields["source"]
        if source not in {"queue", "accounting", "none", "ambiguous"}:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if has_pending_fields and (source != "queue" or fields["state"] != "PENDING"):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if source in {"none", "ambiguous"}:
            if fields["state"] or fields["exit_code"]:
                raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
            return {"state": "unknown", "slurm_state": None, "exit_code": None}
        state = fields["state"]
        exit_code = fields["exit_code"]
        if not _STATE_RE.fullmatch(state):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if source == "queue":
            if exit_code:
                raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        elif not _EXIT_CODE_RE.fullmatch(exit_code):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        result = _map_state(state, exit_code or None)
        if source == "queue" and result["state"] in {"completed", "failed"}:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if has_pending_fields:
            queue_reason = fields["queue_reason"]
            result["queue"] = QueueObservation(
                reason=queue_reason if queue_reason in _PENDING_REASONS else None,
                submitted_at=_queue_timestamp(fields["submitted_at"]),
                eligible_at=_queue_timestamp(fields["eligible_at"]),
                estimated_start_at=_queue_timestamp(fields["estimated_start_at"]),
            )
        return result

    def fetch(self, run_id: str, name: str, limit: int) -> bytes | None:
        run = _require_run_id(run_id)
        if not isinstance(name, str) or name not in RESULT_BASENAMES:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
        if type(limit) is not int or not 1 <= limit <= _MAX_FETCH_BYTES:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
        stdout = self._call(
            _FETCH_REMOTE,
            [self._settings.remote_run_root, run, "FETCH", name, str(limit)],
            stdout_limit=limit + _FETCH_HEADER_ALLOWANCE,
        )
        return _parse_fetch(stdout, limit)

    # -- transport ---------------------------------------------------------

    def _call(
        self,
        script: str,
        arguments: Sequence[str],
        *,
        payload: bytes | None = None,
        stdout_limit: int,
    ) -> bytes:
        remote_command = shlex.join(["/bin/sh", "-c", script, "dftw-slurm", *arguments])
        return self._execute_remote(remote_command, payload=payload, stdout_limit=stdout_limit)

    def _execute_remote(self, remote_command: str, *, payload: bytes | None, stdout_limit: int) -> bytes:
        """Run one fixed remote command; overridden only by offline tests."""

        argv = self._ssh_argv(remote_command)
        result = _run_process(
            argv,
            payload=payload,
            timeout_seconds=self._settings.timeout_seconds,
            stdout_limit=stdout_limit,
        )
        if result.returncode != 0:
            raise WorkbenchError(COMPUTE_SSH_FAILED, _SSH_FAILED_MESSAGE)
        return result.stdout

    def _ssh_argv(self, remote_command: str) -> list[str]:
        settings = self._settings
        argv = [
            "ssh",
            "-F",
            "none",
            "-T",
            "-p",
            str(settings.port),
            "-l",
            settings.user,
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            _ssh_config_value("UserKnownHostsFile", settings.known_hosts),
            "-o",
            "GlobalKnownHostsFile=/dev/null",
            "-o",
            "UpdateHostKeys=no",
            "-o",
            "ClearAllForwardings=yes",
            "-o",
            "ForwardAgent=no",
            "-o",
            "ForwardX11=no",
            "-o",
            "Tunnel=no",
            "-o",
            "PermitLocalCommand=no",
            "-o",
            "ProxyCommand=none",
            "-o",
            "ProxyJump=none",
            "-o",
            "PasswordAuthentication=no",
            "-o",
            "KbdInteractiveAuthentication=no",
            "-o",
            "HostbasedAuthentication=no",
            "-o",
            "PreferredAuthentications=publickey",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "ConnectionAttempts=1",
            "-o",
            f"ConnectTimeout={min(settings.timeout_seconds, 30)}",
        ]
        if settings.identity_file is not None:
            argv += ["-o", _ssh_config_value("IdentityFile", settings.identity_file)]
        argv += [settings.host, remote_command]
        return argv


# ---------------------------------------------------------------------------
# Profile and argument validation


def _validate_profile(profile: object) -> _Settings:
    try:
        host = profile.host  # type: ignore[attr-defined]
        user = profile.user  # type: ignore[attr-defined]
        port = profile.port  # type: ignore[attr-defined]
        known_hosts = profile.known_hosts  # type: ignore[attr-defined]
        identity_file = profile.identity_file  # type: ignore[attr-defined]
        remote_run_root = profile.remote_run_root  # type: ignore[attr-defined]
        timeout_seconds = profile.timeout_seconds  # type: ignore[attr-defined]
    except AttributeError:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE) from None

    host = _validate_host(host)
    if not isinstance(user, str) or not _NAME_RE.fullmatch(user):
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    if type(port) is not int or not 1 <= port <= 65535:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= _MAX_PROFILE_TIMEOUT:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    root = _validate_remote_path(remote_run_root, profile_error=True)
    known_hosts_path = _require_ssh_file(known_hosts)
    identity_path = None if identity_file is None else _require_ssh_file(identity_file)
    return _Settings(
        host=host,
        user=user,
        port=port,
        known_hosts=known_hosts_path,
        identity_file=identity_path,
        remote_run_root=root,
        timeout_seconds=timeout_seconds,
    )


def _validate_host(value: object) -> str:
    """Accept a DNS name, IPv4 literal or canonical IPv6 literal.

    Bracketed IPv6 is normalized to the bare literal OpenSSH resolves.  A
    leading ``-`` and every option-like string are rejected.
    """

    if not isinstance(value, str) or not 1 <= len(value) <= 260 or _has_control(value):
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    candidate = value
    if candidate.startswith("[") or candidate.endswith("]"):
        if len(candidate) < 3 or not candidate.startswith("[") or not candidate.endswith("]"):
            raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
        candidate = candidate[1:-1]
        if "[" in candidate or "]" in candidate:
            raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
        try:
            ipaddress.IPv6Address(candidate)
        except ValueError:
            raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE) from None
        return candidate
    if _HOST_RE.fullmatch(candidate):
        return candidate
    try:
        ipaddress.IPv6Address(candidate)
    except ValueError:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE) from None
    return candidate


def _require_ssh_file(value: object) -> str:
    if isinstance(value, bool):
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    try:
        path = Path(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE) from None
    try:
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
        text = path.resolve().as_posix()
    except OSError:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE) from None
    if not text or '"' in text or "%" in text or "\\" in text or "$" in text or _has_control(text):
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    return text


def _validate_remote_path(value: object, *, profile_error: bool = False) -> str:
    code = "CONFIG_INVALID" if profile_error else COMPUTE_RESULT_INVALID
    message = _PROFILE_MESSAGE if profile_error else _ARGUMENT_MESSAGE

    def invalid() -> WorkbenchError:
        return WorkbenchError(code, message)

    if not isinstance(value, str) or not 1 <= len(value) <= 4096:
        raise invalid()
    if not value.startswith("/") or value == "/" or value.endswith("/") or _has_control(value):
        raise invalid()
    components = value.split("/")[1:]
    if any(component in {"", ".", ".."} for component in components):
        raise invalid()
    return value


def _has_control(value: str) -> bool:
    return any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)


def _paths_overlap(first: str, second: str) -> bool:
    return first == second or first.startswith(second + "/") or second.startswith(first + "/")


def _require_run_id(value: object) -> str:
    if not isinstance(value, str) or not _RUN_ID_RE.fullmatch(value):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    return value


def _require_job_id(value: object) -> str:
    if not isinstance(value, str) or not _JOB_ID_RE.fullmatch(value):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    return value


def _cluster_is_all(value: str) -> bool:
    # Slurm reserves the literal "all" for an all-cluster query; a saved
    # receipt must never select that ambiguous scope.
    return value.casefold() == "all"


def _optional_cluster(value: str) -> str | None:
    if value == "":
        return None
    if not _CLUSTER_RE.fullmatch(value) or _cluster_is_all(value):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    return value


def _require_script(value: object) -> bytes:
    if not isinstance(value, bytes) or not value or len(value) > _MAX_SCRIPT_BYTES or b"\x00" in value:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    return value


def _require_receipt(receipt: object) -> tuple[str, str]:
    if not isinstance(receipt, dict):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    job_id = receipt.get("job_id")
    if not isinstance(job_id, str) or not _JOB_ID_RE.fullmatch(job_id):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    cluster = receipt.get("cluster")
    if cluster is None:
        cluster_text = ""
    elif (
        isinstance(cluster, str)
        and _CLUSTER_RE.fullmatch(cluster)
        and not _cluster_is_all(cluster)
    ):
        cluster_text = cluster
    else:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    return job_id, cluster_text


def _require_exact_keys(fields: dict[str, str], expected: set[str]) -> None:
    if set(fields) != expected:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)


def _require_success_or_fail(fields: dict[str, str]) -> None:
    status = fields["status"]
    if status == "failed":
        _require_failed_shape(fields)
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if status != "ok":
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)


def _require_failed_shape(fields: dict[str, str]) -> None:
    _require_exact_keys(fields, {"status", "reason"})
    reason = fields["reason"]
    if not _REASON_RE.fullmatch(reason):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)


# ---------------------------------------------------------------------------
# Response parsing


def _queue_timestamp(value: str) -> datetime | None:
    if _QUEUE_TIME_RE.fullmatch(value) is None:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=UTC)
    except ValueError:
        return None


def _parse_fields(stdout: bytes, operation: str, allowed: set[str]) -> dict[str, str]:
    try:
        text = stdout.decode("ascii")
    except UnicodeDecodeError:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE) from None
    if "\r" in text or "\x00" in text or not text.endswith("\n"):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    lines = text[:-1].split("\n")
    marker = f"DFTW-SLURM-{operation}-1"
    if not lines or lines[0] != marker:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    fields: dict[str, str] = {}
    for line in lines[1:]:
        key, separator, value = line.partition("=")
        if not separator or not key or key in fields or key not in allowed or "=" in value:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        fields[key] = value
    if "status" not in fields:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    return fields


def _parse_fetch(stdout: bytes, limit: int) -> bytes | None:
    marker = b"DFTW-SLURM-FETCH-1\n"
    head, separator, payload = stdout.partition(b"\n--\n")
    if not stdout.startswith(marker):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    try:
        header_text = head.decode("ascii")
    except UnicodeDecodeError:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE) from None
    if "\r" in header_text or "\x00" in header_text:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if header_text.endswith("\n"):
        header_text = header_text[:-1]
    lines = header_text.split("\n")
    if lines[0] != "DFTW-SLURM-FETCH-1":
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    fields: dict[str, str] = {}
    for line in lines[1:]:
        key, delimiter, value = line.partition("=")
        if not delimiter or not key or key in fields or "=" in value:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        fields[key] = value
    status = fields.get("status")
    if status == "missing":
        _fetch_keys(fields, {"status"})
        if separator:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        return None
    if status in {"invalid", "too_large"}:
        _fetch_keys(fields, {"status"})
        if separator:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if status == "failed":
        _fetch_keys(fields, {"status", "reason"})
        if not _REASON_RE.fullmatch(fields["reason"]) or separator:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if status != "ok":
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    _fetch_keys(fields, {"status", "size", "sha256"})
    if separator != b"\n--\n":
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    size_text = fields["size"]
    digest = fields["sha256"]
    if not size_text.isdigit() or int(size_text) > limit:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if not _SHA256_RE.fullmatch(digest):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if len(payload) != int(size_text):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if hashlib.sha256(payload).hexdigest() != digest:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    return payload


def _fetch_keys(fields: dict[str, str], expected: set[str]) -> None:
    if set(fields) != expected:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)


def _map_state(state: str, exit_code: str | None) -> dict[str, Any]:
    base = state.split(" ", 1)[0]
    if base in _QUEUED_STATES:
        return {"state": "queued", "slurm_state": base, "exit_code": None}
    if base in _ACTIVE_STATES:
        return {"state": "running", "slurm_state": base, "exit_code": None}
    if base == "COMPLETED":
        mapped = "completed" if exit_code in {None, "0:0"} else "failed"
        return {"state": mapped, "slurm_state": base, "exit_code": exit_code}
    if base in _FAILED_STATES:
        return {"state": "failed", "slurm_state": base, "exit_code": exit_code}
    return {"state": "unknown", "slurm_state": base, "exit_code": None}


# ---------------------------------------------------------------------------
# Local process execution


def _run_process(
    argv: Sequence[str],
    *,
    payload: bytes | None,
    timeout_seconds: float,
    stdout_limit: int,
    stderr_limit: int = _MAX_STDERR_BYTES,
) -> _ProcessResult:
    """Run a fixed argv without a local shell, bounded in time and bytes.

    stderr is counted but never retained or surfaced; callers only receive a
    static error message.
    """

    try:
        process = subprocess.Popen(
            list(argv),
            stdin=subprocess.PIPE if payload is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            env=_child_environment(),
        )
    except (OSError, ValueError):
        raise WorkbenchError(COMPUTE_SSH_FAILED, _SSH_FAILED_MESSAGE) from None

    deadline = time.monotonic() + timeout_seconds
    overflow = threading.Event()
    stdout_chunks: list[bytes] = []
    stderr_count = 0

    def terminate() -> None:
        try:
            process.kill()
        except OSError:
            pass

    def read_stream(stream: Any, limit: int, chunks: list[bytes] | None) -> int:
        total = 0
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    overflow.set()
                    terminate()
                    break
                if chunks is not None:
                    chunks.append(chunk)
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass
        return total

    def write_payload() -> None:
        try:
            if process.stdin is not None:
                process.stdin.write(payload or b"")
                process.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    def count_stderr() -> None:
        nonlocal stderr_count
        stderr_count = read_stream(process.stderr, stderr_limit, None)  # type: ignore[arg-type]

    threads: list[threading.Thread] = [
        threading.Thread(target=read_stream, args=(process.stdout, stdout_limit, stdout_chunks), daemon=True),
        threading.Thread(target=count_stderr, daemon=True),
    ]
    if payload is not None:
        threads.append(threading.Thread(target=write_payload, daemon=True))
    timed_out = False
    try:
        for thread in threads:
            thread.start()
        process.wait(timeout=max(0.001, deadline - time.monotonic()))
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        if isinstance(exc, KeyboardInterrupt):
            raise
        timed_out = True

    for thread in threads:
        thread.join(timeout=5)
    if any(thread.is_alive() for thread in threads):
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        raise WorkbenchError(COMPUTE_SSH_FAILED, _SSH_FAILED_MESSAGE)

    if timed_out or overflow.is_set():
        raise WorkbenchError(COMPUTE_SSH_FAILED, _SSH_FAILED_MESSAGE)
    return _ProcessResult(returncode=process.returncode, stdout=b"".join(stdout_chunks), stderr_bytes=stderr_count)


def _ssh_config_value(keyword: str, value: str) -> str:
    return f'{keyword}="{value}"'


def _child_environment() -> dict[str, str]:
    """Keep the local agent socket, but never a GUI askpass or X display.

    ``IdentitiesOnly=yes`` plus the registered ``IdentityFile`` restricts which
    agent key can sign; ``ForwardAgent=no`` keeps the agent off the remote host.
    """

    environment = dict(os.environ)
    for name in ("SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "DISPLAY"):
        environment.pop(name, None)
    return environment
