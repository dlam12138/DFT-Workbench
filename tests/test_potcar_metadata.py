from __future__ import annotations

import json
from pathlib import Path

from dft_workbench.plugins.vasp.parser.inputs import parse_potcar_metadata

# Format-faithful synthetic POTCAR header. Real VASP POTCAR files indent every
# TITEL/ENMAX line; this fixture exists only to lock that layout down.
POTCAR_WITH_INDENTED_METADATA = """\
  PAW_PBE Si 05Jan2001
    13.0000000000000
  parameters from file:
    1
    3
     3.0000000000000
   TITEL  = PAW_PBE Si 05Jan2001
   LULTRA =        F
   IUNSCR =        1    unscreen: 0-lin 1-nonlin 2-no
   RCORE  =     1.312
   ENMAX  =  245.345
   ---------------------------------------
   END OF POTCAR
"""


def test_potcar_metadata_accepts_indented_titel_and_enmax(tmp_path: Path) -> None:
    path = tmp_path / "POTCAR"
    path.write_text(POTCAR_WITH_INDENTED_METADATA, encoding="utf-8")

    payload = parse_potcar_metadata(path)

    assert payload["status"] == "ok"
    assert payload["titel"] == ["PAW_PBE Si 05Jan2001"]
    assert payload["enmax"] == [245.345]
    assert payload["max_enmax"] == 245.345


def test_potcar_metadata_reads_concatenated_species(tmp_path: Path) -> None:
    text = (
        "  PAW_PBE Si 05Jan2001\n"
        "   TITEL  = PAW_PBE Si 05Jan2001\n"
        "   ENMAX  =  245.345\n"
        "  PAW_PBE O 08Apr2002\n"
        "   TITEL  = PAW_PBE O 08Apr2002\n"
        "   ENMAX  =  400.000\n"
    )
    path = tmp_path / "POTCAR"
    path.write_text(text, encoding="utf-8")

    payload = parse_potcar_metadata(path)

    assert payload["titel"] == ["PAW_PBE Si 05Jan2001", "PAW_PBE O 08Apr2002"]
    assert payload["enmax"] == [245.345, 400.0]
    assert payload["max_enmax"] == 400.0


def test_potcar_metadata_unreadable_keeps_stable_shape(tmp_path: Path) -> None:
    payload = parse_potcar_metadata(tmp_path / "missing-POTCAR")

    assert payload == {"status": "unreadable", "titel": [], "enmax": [], "max_enmax": None}


def test_potcar_metadata_does_not_return_body_text(tmp_path: Path) -> None:
    path = tmp_path / "POTCAR"
    path.write_text(POTCAR_WITH_INDENTED_METADATA, encoding="utf-8")

    encoded = json.dumps(parse_potcar_metadata(path), ensure_ascii=False)

    assert "parameters from file" not in encoded
    assert "IUNSCR" not in encoded
    assert "RCORE" not in encoded
    assert "END OF POTCAR" not in encoded
