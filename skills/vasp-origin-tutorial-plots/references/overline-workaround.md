# Origin text overlines: bounded workaround

The local Chinese Origin 2024 SR1 rendered extra overlines even for plain labels.
Plain text, verbatim notation, font/background flags, polygon text output and an
in-process resource-language change did not remove them. The matching support
thread is <https://my.originlab.com/forum/topic.asp?TOPIC_ID=48367>.

`scripts/clean_origin_overlines.py` is a workaround for the validated white,
boxed-axis tutorial figures. It is not a general PDF cleaner or a font-engine fix.
It identifies isolated black horizontal/vertical strokes outside the axes, plus
the known element-PDOS legend region, then adds white graphic lines to the Origin
project at those positions. The mask plan records every stroke. Data and native
text labels remain editable, as do the masks. Moving a label or changing the
background requires regenerating the masks.

Run the ordinary renderer first. Retain its completed output as the immutable
source, and use new output paths. Analyze with a Python environment containing
PyMuPDF, then apply with the plugin's Origin-capable Python:

```powershell
python clean_origin_overlines.py analyze --source <completed-run> --output <mask-plan.json>
<origin-python> clean_origin_overlines.py apply --source <completed-run> --output <NEW_DIRECTORY> --masks <mask-plan.json> --plugin-root <plugin>
```

Check identified bars against actual PDF/PNG labels before applying. Do not use
this geometry heuristic for black data curves, nonwhite backgrounds, unboxed
panels, legitimate overbars, or different legend layouts. Its expected range of
1–20 strokes per graph is a stop condition, not proof that a match is correct.

Afterward independently reopen the saved OPJU, recompute worksheet fingerprints,
and export representative DOS/band images again. Plain-line plots need zero
symbol kind and size; a saved graph can otherwise reveal latent symbols that
were absent in its initial export. Review every final PNG and PDF for intact
letters, missing ticks, retained data, legend and high-symmetry labels. Disclose
the masking method; do not present it as a repaired Origin installation.
