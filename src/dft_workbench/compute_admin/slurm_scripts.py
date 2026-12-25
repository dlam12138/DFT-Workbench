"""Fixed POSIX ``sh`` programs executed remotely by :mod:`dft_workbench.compute_admin.slurm`."""

from __future__ import annotations

# JobArrayId is the qualified ID from %i, including array and heterogeneous offsets.
_QUEUE_FORMAT = (
    "JobArrayId:0|,State:0|,UserName:0|,SubmitTime:0|,EligibleTime:0|,"
    "StartTime:0|,Reason:0|,Name:0|end"
)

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

# ---------------------------------------------------------------------------
# Fixed remote POSIX sh programs.  Values always arrive as positional
# parameters; the programs below never interpolate caller text into code.

_CHECK_REMOTE = r"""set -eu
LC_ALL=C
export LC_ALL
unset SLURM_CLUSTERS SINFO_ALL SINFO_FEDERATION SQUEUE_FEDERATION SQUEUE_SIBLING SACCT_FEDERATION SCONTROL_ALL
root=$1
input=$2
vasp=$3
partition=$4
login_user=$5
mpi_launcher=${6:-srun}
env_setup=${7:-}
accounting_mode=${8:-sacct}

case "$mpi_launcher" in
    srun|mpirun) ;;
    *) exit 2 ;;
esac
case "$accounting_mode" in
    sacct|scontrol_marker) ;;
    *) exit 2 ;;
esac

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

check_mpirun() {
    if [ -n "$env_setup" ]; then
        readable_input "$env_setup" &&
            /bin/bash -c 'set +u; unset SETVARS_COMPLETED; . "$1" >/dev/null 2>&1 && command -v mpirun >/dev/null 2>&1' dftw-env "$env_setup"
    else
        command -v mpirun
    fi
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
if [ -n "$input" ]; then
    if physical_directory "$input" 2>/dev/null; then
        printf 'input_dir=ok\n'
        for name in INCAR POSCAR KPOINTS POTCAR; do
            check "$name" readable_input "$input/$name"
        done
    else
        printf 'input_dir=failed\nINCAR=skipped\nPOSCAR=skipped\nKPOINTS=skipped\nPOTCAR=skipped\n'
    fi
fi
check vasp_executable executable_file "$vasp"
if [ -n "$env_setup" ]; then
    check env_setup_script readable_input "$env_setup"
fi
check bash executable_file /bin/bash
check sha256sum command -v sha256sum
check sbatch command -v sbatch
if [ "$mpi_launcher" = "mpirun" ]; then
    check mpirun check_mpirun
else
    check srun command -v srun
fi
check partition_up partition_up
check queue_query squeue --local --noheader --user="$login_user" --format='%i'
if [ "$accounting_mode" = "scontrol_marker" ]; then
    check scontrol command -v scontrol
else
    check accounting_query sacct --local --noheader --allocations --user="$login_user" --starttime=now --format=JobIDRaw
fi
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
    printf 'DFTW-SLURM-%s-1\nstatus=failed\nreason=%s\n' "$marker" "$1"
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
    if [ ! -e "$receipt_file" ] && [ ! -L "$receipt_file" ]; then
        # A successful sbatch may leave a complete receipt here if rename fails.
        receipt_file="$rundir/.submit.receipt.tmp"
    fi
    if [ -L "$receipt_file" ]; then fail receipt_invalid; fi
    if [ ! -e "$receipt_file" ]; then return 1; fi
    if [ ! -f "$receipt_file" ]; then fail receipt_invalid; fi
    receipt_size=$(wc -c < "$receipt_file" 2>/dev/null | tr -d ' ')
    case "$receipt_size" in
        ''|*[!0-9]*) fail receipt_invalid ;;
    esac
    if [ "$receipt_size" -gt 4096 ]; then fail receipt_invalid; fi
    receipt_lines=0
    r_run=''
    r_job=''
    r_cluster=''
    while :; do
        if ! IFS= read -r line; then
            if [ -z "$line" ]; then break; fi
            if [ "$receipt_file" = "$rundir/.submit.receipt.tmp" ]; then fail receipt_invalid; fi
        fi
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
accounting_mode=${3:-sacct}
validate_job_id "$job_id"
validate_cluster "$cluster"
case "$accounting_mode" in
    sacct|scontrol_marker) ;;
    *) fail accounting_mode_invalid ;;
esac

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

read_exit_marker() {
    marker_file="$rundir/dftw.exit"
    if [ -L "$marker_file" ]; then fail marker_invalid; fi
    if [ ! -e "$marker_file" ]; then return 1; fi
    if [ ! -f "$marker_file" ]; then fail marker_invalid; fi
    marker_size=$(wc -c < "$marker_file" 2>/dev/null | tr -d ' ')
    case "$marker_size" in
        ''|*[!0-9]*) fail marker_invalid ;;
    esac
    if [ "$marker_size" -gt 4096 ]; then fail marker_invalid; fi
    marker_lines=0
    m_run=''
    m_job=''
    m_exit=''
    while IFS= read -r line; do
        marker_lines=$((marker_lines + 1))
        case "$marker_lines" in
            1) if [ "$line" != "DFTW-SLURM-EXIT-1" ]; then fail marker_invalid; fi ;;
            2) case "$line" in run_id=*) m_run=${line#run_id=} ;; *) fail marker_invalid ;; esac ;;
            3) case "$line" in job_id=*) m_job=${line#job_id=} ;; *) fail marker_invalid ;; esac ;;
            4) case "$line" in exit_code=*) m_exit=${line#exit_code=} ;; *) fail marker_invalid ;; esac ;;
            *) fail marker_invalid ;;
        esac
    done < "$marker_file"
    if [ "$marker_lines" -ne 4 ]; then fail marker_invalid; fi
    if [ "$m_run" != "$run" ]; then fail marker_invalid; fi
    if [ "$m_job" != "$job_id" ]; then fail marker_invalid; fi
    case "$m_exit" in
        ''|:*|*:|*:*:*) fail marker_invalid ;;
        *[!0-9:]*) fail marker_invalid ;;
        *:*) ;;
        *) fail marker_invalid ;;
    esac
    return 0
}

if [ "$accounting_mode" = "scontrol_marker" ]; then
    sc_scope=--local
    [ -z "$cluster" ] || sc_scope="--cluster=$cluster"
    unset SCONTROL_ALL
    if sc_output=$(scontrol "$sc_scope" show job -o "$job_id" 2>/dev/null) && [ -n "$sc_output" ]; then
        sc_parsed=$(printf '%s\n' "$sc_output" | awk '
            NF == 0 { next }
            {
                lines++
                if (lines == 1) {
                    for (i = 1; i <= NF; i++) {
                        tok = $i
                        if (!have_id && tok ~ /^JobId=/) { id = substr(tok, 7); have_id = 1 }
                        else if (!have_user && tok ~ /^UserId=/) {
                            u = substr(tok, 8)
                            sub(/\(.*/, "", u)
                            user = u
                            have_user = 1
                        }
                        else if (!have_name && tok ~ /^JobName=/) { jname = substr(tok, 9); have_name = 1 }
                        else if (!have_state && tok ~ /^JobState=/) { st = substr(tok, 10); have_state = 1 }
                        else if (!have_exit && tok ~ /^ExitCode=/) { ec = substr(tok, 10); have_exit = 1 }
                    }
                }
            }
            END {
                if (index(id user jname st ec, "|") > 0) { lines = 2 }
                printf "%d|%s|%s|%s|%s|%s\n", lines, id, user, jname, st, ec
            }
        ' 2>/dev/null) || fail state_invalid
        IFS='|' read -r sc_lines sc_id sc_user sc_name sc_state sc_exit <<EOF
$sc_parsed
EOF
        if [ "$sc_lines" != "1" ] || [ "$sc_id" != "$job_id" ] || [ "$sc_user" != "$me" ] || [ "$sc_name" != "$name" ]; then
            printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=ambiguous\nstate=\nexit_code=\n'
            exit 0
        fi
        case "$sc_state" in
            ''|*[!A-Za-z0-9_]*) fail state_invalid ;;
        esac
        sc_terminal=0
        case "$sc_state" in
            COMPLETED|FAILED|CANCELLED|TIMEOUT|NODE_FAIL|BOOT_FAIL|DEADLINE|OUT_OF_MEMORY|REVOKED)
                sc_terminal=1 ;;
        esac
        if [ "$sc_terminal" -eq 0 ]; then
            printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=queue\nstate=%s\nexit_code=\n' "$sc_state"
            exit 0
        fi
        case "$sc_exit" in
            ''|:*|*:|*:*:*) fail exit_invalid ;;
            *[!0-9:]*) fail exit_invalid ;;
            *:*) ;;
            *) fail exit_invalid ;;
        esac
        if [ -e "$rundir/dftw.exit" ] || [ -L "$rundir/dftw.exit" ]; then
            read_exit_marker || fail marker_invalid
            if [ "$sc_state" = "COMPLETED" ] && [ "$sc_exit" = "0:0" ] && [ "$m_exit" != "0:0" ]; then
                printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=ambiguous\nstate=\nexit_code=\n'
                exit 0
            fi
        fi
        printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=scontrol\nstate=%s\nexit_code=%s\n' "$sc_state" "$sc_exit"
        exit 0
    fi
    if read_exit_marker; then
        if [ "$m_exit" = "0:0" ]; then
            m_state=COMPLETED
        else
            m_state=FAILED
        fi
        printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=marker\nstate=%s\nexit_code=%s\n' "$m_state" "$m_exit"
        exit 0
    fi
    printf 'DFTW-SLURM-STATUS-1\nstatus=ok\nsource=none\nstate=\nexit_code=\n'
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


_POTCAR_HEADER_AWK = r"""
BEGIN { titel = ""; enmax = ""; vrhfin = "" }
NR > 200 { exit }
{
    line = $0
    sub(/\r$/, "", line)
    if (line ~ /^[ \t]*TITEL[ \t]*=/) {
        val = line
        sub(/^[ \t]*TITEL[ \t]*=[ \t]*/, "", val)
        sub(/[ \t]*$/, "", val)
        gsub(/[|=]/, " ", val)
        titel = substr(val, 1, 96)
    } else if (line ~ /^[ \t]*ENMAX[ \t]*=/) {
        val = line
        sub(/^[ \t]*ENMAX[ \t]*=[ \t]*/, "", val)
        sub(/[ \t;].*$/, "", val)
        gsub(/[|=]/, "", val)
        enmax = substr(val, 1, 32)
    } else if (line ~ /^[ \t]*VRHFIN[ \t]*=/) {
        val = line
        sub(/^[ \t]*VRHFIN[ \t]*=[ \t]*/, "", val)
        sub(/[ \t]*$/, "", val)
        gsub(/[|=]/, " ", val)
        vrhfin = substr(val, 1, 64)
    }
    if (titel != "" && enmax != "" && vrhfin != "") { exit }
}
END {
    if (titel == "" || enmax == "") { exit 2 }
    printf "%s|%s|%s\n", enmax, titel, vrhfin
}
"""


_POTCAR_HELPER_SH = (
    r"""
validate_alias() {
    a=$1
    case "$a" in
        ''|.*|*[!A-Za-z0-9._-]*) return 1 ;;
    esac
    case "$a" in
        *..*) return 1 ;;
    esac
    if [ ${#a} -gt 32 ]; then return 1; fi
    return 0
}

validate_lib_dir() {
    lib=$1
    case "$lib" in
        /*) ;;
        *) return 1 ;;
    esac
    if [ "$lib" = "/" ]; then return 1; fi
    case "$lib" in
        */) return 1 ;;
    esac
    if [ "$lib" = "$root" ]; then return 1; fi
    case "$lib" in
        "$root"/*) return 1 ;;
    esac
    case "$root" in
        "$lib"/*) return 1 ;;
    esac
    lib_phys=$(cd "$lib" 2>/dev/null && pwd -P) || return 1
    if [ "$lib_phys" != "$lib" ]; then return 1; fi
    return 0
}

inspect_potcar_alias() {
    lib=$1
    alias_name=$2
    pot_dir="$lib/$alias_name"
    pot_file="$pot_dir/POTCAR"
    pot_reason=''
    pot_sha=''
    pot_meta=''
    if ! validate_alias "$alias_name"; then
        pot_reason='alias_invalid'
        return 1
    fi
    if [ -L "$pot_dir" ] || [ ! -d "$pot_dir" ]; then
        pot_reason='alias_missing'
        return 1
    fi
    dir_phys=$(cd "$pot_dir" 2>/dev/null && pwd -P) || { pot_reason='alias_missing'; return 1; }
    if [ "$dir_phys" != "$pot_dir" ]; then
        pot_reason='alias_mismatch'
        return 1
    fi
    if [ -L "$pot_file" ] || [ ! -f "$pot_file" ] || [ ! -r "$pot_file" ]; then
        pot_reason='potcar_invalid'
        return 1
    fi
    pot_size=$(wc -c < "$pot_file" 2>/dev/null | tr -d ' ')
    case "$pot_size" in
        ''|*[!0-9]*) pot_reason='potcar_invalid'; return 1 ;;
    esac
    if [ "$pot_size" -lt 1 ] || [ "$pot_size" -gt 33554432 ]; then
        pot_reason='potcar_invalid'
        return 1
    fi
    sha_line=$(sha256sum "$pot_file" 2>/dev/null) || { pot_reason='sha_failed'; return 1; }
    pot_sha=${sha_line%% *}
    case "$pot_sha" in
        *[!0-9a-f]*) pot_reason='sha_failed'; return 1 ;;
    esac
    if [ ${#pot_sha} -ne 64 ]; then
        pot_reason='sha_failed'
        return 1
    fi
    pot_meta=$(awk '"""
    + _POTCAR_HEADER_AWK
    + r"""' "$pot_file" 2>/dev/null) || { pot_reason='metadata_missing'; return 1; }
    if [ -z "$pot_meta" ]; then
        pot_reason='metadata_missing'
        return 1
    fi
    return 0
}
"""
)


_POTCAR_CHECK_REMOTE = (
    r"""set -eu
LC_ALL=C
export LC_ALL
unset SLURM_CLUSTERS SINFO_ALL SINFO_FEDERATION SQUEUE_FEDERATION SQUEUE_SIBLING SACCT_FEDERATION
root=$1
lib=$2
aliases_csv=$3
"""
    + _POTCAR_HELPER_SH
    + r"""
if [ -z "$aliases_csv" ]; then
    printf 'DFTW-SLURM-POTCAR-CHECK-1\nstatus=failed\nreason=aliases_invalid\n'
    exit 0
fi
printf 'DFTW-SLURM-POTCAR-CHECK-1\nstatus=ok\n'
if ! validate_lib_dir "$lib"; then
    printf 'lib=failed\n'
    exit 0
fi
printf 'lib=ok\n'
rest=$aliases_csv
idx=0
while :; do
    case "$rest" in
        *,*) item=${rest%%,*}; rest=${rest#*,} ;;
        *) item=$rest; rest='' ;;
    esac
    idx=$((idx + 1))
    if [ "$idx" -gt 32 ]; then
        break
    fi
    if inspect_potcar_alias "$lib" "$item"; then
        printf 'alias_%s=%s|ok|%s|%s\n' "$idx" "$item" "$pot_sha" "$pot_meta"
    else
        printf 'alias_%s=%s|failed|%s\n' "$idx" "$item" "$pot_reason"
    fi
    if [ -z "$rest" ]; then
        break
    fi
done
"""
)


_SUBMIT_DERIVED_REMOTE = (
    _COMMON_REMOTE
    + _POTCAR_HELPER_SH
    + r"""
validate_run
require_root
lib=$1
aliases_csv=$2
incar_lines=$3
incar_sha=$4
poscar_lines=$5
poscar_sha=$6
kpoints_lines=$7
kpoints_sha=$8
script_lines=$9
script_sha=${10}

validate_lib_dir "$lib" || fail lib_invalid
if [ -z "$aliases_csv" ]; then fail aliases_invalid; fi
for nval in "$incar_lines" "$poscar_lines" "$kpoints_lines" "$script_lines"; do
    case "$nval" in
        ''|0|*[!0-9]*) fail line_count_invalid ;;
    esac
    if [ ${#nval} -gt 8 ]; then fail line_count_invalid; fi
done
for hval in "$incar_sha" "$poscar_sha" "$kpoints_sha" "$script_sha"; do
    case "$hval" in
        ''|*[!0-9a-f]*) fail hash_invalid ;;
    esac
    if [ ${#hval} -ne 64 ]; then fail hash_invalid; fi
done

# Pre-validate every POTCAR segment before creating $rundir or calling sbatch.
seg_count=0
rest=$aliases_csv
while :; do
    case "$rest" in
        *,*) item=${rest%%,*}; rest=${rest#*,} ;;
        *) item=$rest; rest='' ;;
    esac
    seg_count=$((seg_count + 1))
    if [ "$seg_count" -gt 32 ]; then fail aliases_invalid; fi
    if ! inspect_potcar_alias "$lib" "$item"; then fail "$pot_reason"; fi
    if [ -z "$rest" ]; then break; fi
done

if ! mkdir "$rundir" 2>/dev/null; then
    fail run_exists
fi

if ! DFTW_F1="$rundir/INCAR" DFTW_F2="$rundir/POSCAR" DFTW_F3="$rundir/KPOINTS" DFTW_F4="$rundir/job.sh" \
    awk -v n1="$incar_lines" -v n2="$poscar_lines" -v n3="$kpoints_lines" -v n4="$script_lines" '
        BEGIN {
            f1 = ENVIRON["DFTW_F1"]; f2 = ENVIRON["DFTW_F2"]
            f3 = ENVIRON["DFTW_F3"]; f4 = ENVIRON["DFTW_F4"]
            t = n1 + n2 + n3 + n4
            bad = 0
        }
        NR <= n1 { print > f1; next }
        NR <= n1 + n2 { print > f2; next }
        NR <= n1 + n2 + n3 { print > f3; next }
        NR <= t { print > f4; next }
        { bad = 1 }
        END {
            close(f1); close(f2); close(f3); close(f4)
            if (bad || NR != t) exit 2
        }
    ' 2>/dev/null; then
    fail payload_split_failed
fi

check_sha() {
    target_file=$1
    expected_sha=$2
    if ! line_sha=$(sha256sum "$target_file" 2>/dev/null); then fail sha_failed; fi
    actual_sha=${line_sha%% *}
    if [ "$actual_sha" != "$expected_sha" ]; then fail input_hash_mismatch; fi
}

check_sha "$rundir/INCAR" "$incar_sha"
check_sha "$rundir/POSCAR" "$poscar_sha"
check_sha "$rundir/KPOINTS" "$kpoints_sha"
check_sha "$rundir/job.sh" "$script_sha"

# Assemble POTCAR strictly from validated site library paths; never emit body text.
potcar_out="$rundir/POTCAR"
: > "$potcar_out" || fail potcar_assemble_failed
segment_report=''
seg_idx=0
rest=$aliases_csv
while :; do
    case "$rest" in
        *,*) item=${rest%%,*}; rest=${rest#*,} ;;
        *) item=$rest; rest='' ;;
    esac
    seg_idx=$((seg_idx + 1))
    if ! inspect_potcar_alias "$lib" "$item"; then fail "$pot_reason"; fi
    cat "$lib/$item/POTCAR" >> "$potcar_out" 2>/dev/null || fail potcar_assemble_failed
    segment_report="${segment_report}segment_${seg_idx}=${item}|${pot_sha}|${pot_meta}
"
    if [ -z "$rest" ]; then break; fi
done

if ! pot_line=$(sha256sum "$potcar_out" 2>/dev/null); then fail sha_failed; fi
assembled_pot_sha=${pot_line%% *}
case "$assembled_pot_sha" in
    *[!0-9a-f]*) fail sha_failed ;;
esac
if [ ${#assembled_pot_sha} -ne 64 ]; then fail sha_failed; fi

if ! chmod 600 "$rundir/job.sh" "$potcar_out" 2>/dev/null; then fail script_write_failed; fi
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
printf 'DFTW-SLURM-SUBMIT-DERIVED-1\nstatus=ok\njob_id=%s\ncluster=%s\npotcar_sha256=%s\npotcar_segments=%s\n%s' \
    "$job_id" "$cluster" "$assembled_pot_sha" "$seg_idx" "$segment_report"
"""
)
