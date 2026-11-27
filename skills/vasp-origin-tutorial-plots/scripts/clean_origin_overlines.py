"""Remove observed Origin text-rendering bars with editable white graphic masks.

Two stages use separate interpreters: analyze needs PyMuPDF; apply needs the
Origin plugin environment. This is a white-background workaround, not a repair
to Origin's font engine. Every mask is recorded and remains editable in OPJU.
"""
from pathlib import Path
import argparse
import json
import math
import shutil
import sys


def analyze(source, output):
    import fitz

    record = json.loads((source / 'origin-results.json').read_text(encoding='utf-8'))
    if not record.get('success'):
        raise ValueError('Source Origin run did not finish successfully')
    results = {'source': str(source), 'graphs': []}
    for figure in record['figures']:
        graph = figure['id']
        with fitz.open(source / (graph + '.pdf')) as doc:
            if len(doc) != 1:
                raise ValueError('Expected a single-page Origin figure')
            page = doc[0]
            paths = []
            for path in page.get_drawings():
                if (path['type'] == 's' and path['color'] is not None
                        and max(path['color']) < .02 and len(path['items']) == 1
                        and path['items'][0][0] == 'l'):
                    _, a, b = path['items'][0]
                    if abs(a.x-b.x) < .01 or abs(a.y-b.y) < .01:
                        paths.append((a, b, path['width']))
            thick = max(width for a, b, width in paths)
            frame = [(a, b) for a, b, width in paths if width >= thick * .95 and abs(a-b) > 50]
            x0 = min(min(a.x, b.x) for a, b in frame)
            x1 = max(max(a.x, b.x) for a, b in frame)
            y0 = min(min(a.y, b.y) for a, b in frame)
            y1 = max(max(a.y, b.y) for a, b in frame)
            masks = []
            for a, b, width in paths:
                if width >= thick * .85:
                    continue
                x, y = (a.x+b.x)/2, (a.y+b.y)/2
                outside = x < x0-1 or x > x1+1 or y < y0-1 or y > y1+1
                legend = (graph == 'ElementPDOS' and x > x0+.55*(x1-x0)
                          and y0+2 < y < y0+.35*(y1-y0) and abs(a.y-b.y) < .01)
                if outside or legend:
                    masks.append({'points': [list(a), list(b)], 'pdf_width': width,
                                  'region': 'outside axes' if outside else 'legend'})
            if not 1 <= len(masks) <= 20:
                raise ValueError(f'Unexpected text-bar count for {graph}: {len(masks)}')
            results['graphs'].append({'id': graph, 'frame': [x0, y0, x1, y1], 'masks': masks})
    output.write_text(json.dumps(results, indent=2), encoding='utf-8')
    print('Identified text-rendering bars:', {g['id']: len(g['masks']) for g in results['graphs']})


def apply(source, output, masks_path, plugin_root):
    if output.exists():
        raise ValueError('Output directory exists; choose a new directory')
    output.mkdir(parents=True)
    sys.path.insert(0, str(plugin_root / 'python'))
    from origin_studio.config import WorkerConfig
    from origin_studio.session import OriginSession

    masks = json.loads(masks_path.read_text(encoding='utf-8'))
    run = json.loads((source / 'origin-results.json').read_text(encoding='utf-8'))
    if Path(masks['source']).resolve() != source:
        raise ValueError('Mask plan belongs to a different source run')
    cfg = WorkerConfig(session_id='text-bar-cleanup', runtime_key='text-bar-cleanup',
        data_dir=str(output / '.runtime'), runtime_dir=str(output / '.runtime'),
        allowed_roots=(str(source), str(output)), origin_visible=False,
        plugin_version='0.1.1', host_version='skill-cleanup', startup_timeout_sec=180,
        request_timeout_sec=180, max_rows=2000000, max_columns=256)
    session = OriginSession(cfg)
    report = {'method': 'editable white masks over isolated text-rendering strokes', 'graphs': []}
    try:
        session.open_project(str(source / 'VASP_tutorial.opju'), readonly=False)
        op = session.op
        for spec in masks['graphs']:
            graph = op.find_graph(spec['id'])
            layer = graph[0]
            graph_record = next(g for g in session.manifest['graphs'] if g['name'] == spec['id'])
            if graph_record['plotType'] == 'line':
                # The old styling set a symbol shape even on plain lines; after
                # OPJU reopen Origin displays those latent symbols. Clear them.
                for plot in layer.plot_list():
                    plot.symbol_interior = 0
                    plot.symbol_kind = 0
                    plot.symbol_size = 0
            x0, y0, x1, y1 = spec['frame']
            xmin, xmax = map(float, layer.xlim[:2])
            ymin, ymax = map(float, layer.ylim[:2])
            def xy(point):
                return xmin + (point[0]-x0)/(x1-x0)*(xmax-xmin), ymax - (point[1]-y0)/(y1-y0)*(ymax-ymin)
            for mask in spec['masks']:
                points = [p[:] for p in mask['points']]
                if not all(math.isfinite(v) for p in points for v in p):
                    raise ValueError('Non-finite mask coordinate')
                axis = 0 if abs(points[0][1] - points[1][1]) < .01 else 1
                direction = 1 if points[1][axis] >= points[0][axis] else -1
                points[0][axis] -= direction * .8
                points[1][axis] += direction * .8
                a, b = xy(points[0]), xy(points[1])
                line = layer.add_line(*a, *b)
                line.color = op.ocolor('white')
                line.width = 1.8
                line.type = 1
                line.set_int('clip', 0)
            figure = next(f for f in run['figures'] if f['id'] == spec['id'])
            # Preserve requested source raster width.
            from PIL import Image
            with Image.open(source / (spec['id'] + '.png')) as image:
                width = image.width
            op.lt_exec('doc -uw')
            for fmt in ['png', 'pdf']:
                result = session.export_graph(graph_name=spec['id'], fmt=fmt, width_px=width,
                                              dpi=600 if fmt == 'png' else None)
                shutil.copyfile(result['temp_path'], output / (spec['id'] + '.' + fmt))
            report['graphs'].append({'id': spec['id'], 'mask_count': len(spec['masks'])})
        session.manifest['textRenderingWorkaround'] = report
        session.save_project(str(output / 'VASP_tutorial.opju'))
        report['success'] = True
    finally:
        session.shutdown()
        (output / 'cleanup-results.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['analyze', 'apply'])
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--masks', type=Path)
    parser.add_argument('--plugin-root', type=Path)
    args = parser.parse_args()
    source = args.source.resolve()
    if args.mode == 'analyze':
        analyze(source, args.output.resolve())
    else:
        if args.masks is None or args.plugin_root is None:
            parser.error('apply requires --masks and --plugin-root')
        apply(source, args.output.resolve(), args.masks.resolve(), args.plugin_root.resolve())
