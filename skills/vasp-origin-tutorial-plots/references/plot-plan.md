# Plot plan for the fixed Origin runner

A plan is JSON with `title` and `plots`. Each plot contains a unique safe `id`, a CSV `source`
(relative to the plan file), `title`, optional import `columns` metadata, and a `graph` object
matching `origin_graph_create` except `dataset_id`/`graph_name` (provided by the runner).
Use `export_width_px` to choose raster width; the runner always requests 600 dpi.

```json
{
  "title": "Tutorial figures",
  "plots": [{
    "id": "PDOS", "title": "Element projected DOS", "source": "data/pdos.csv",
    "graph": {
      "x": 1, "x_columns": [1, 2, 3], "y_columns": [0, 0, 0], "plot_type": "line",
      "x_title": "DOS (states/eV/cell)", "y_title": "E - E_F (eV)",
      "x_limits": [0, 15, 5], "y_limits": [-4, 4, 1],
      "style_preset": "publication",
      "style": {
        "pageWidthCm": 9, "pageHeightCm": 18,
        "curveColors": ["#AAB2BF", "#D55E00", "#0072B2"],
        "boxedAxes": true, "referenceY": 0,
        "legend": true, "legendFontSize": 8
      }
    }
  }]
}
```

In this example the CSV columns are energy, total DOS, element A DOS and element B DOS.
`x_columns` pairs each density column with the common energy column as Y, avoiding
axis-exchange ambiguities. Titles and limits refer directly to physical X/Y axes.
The values are example layout bounds, not universal physical defaults.
`curveColors` follows plot order. A line-only gray TDOS avoids ambiguous horizontal fill baselines.

For bands use X=cumulative k-distance and multiple Y=shifted band energies.
`guides` is an array of `{x: number, label: string}`. Use `style.guideLineStyle="dash"`,
`style.guideLabelPosition="bottom"`, `style.hideXTickLabels=true`, and `style.referenceY=0`.

These controls require the local extended Origin Studio implementation; inspect current schemas.
The runner refuses existing output directories and stops on a failed tool result. A dry run only
checks basic plan/source/plugin/interpreter paths, not scientific correctness or COM availability.
After a failed run choose a fresh output directory; retain prior evidence.
