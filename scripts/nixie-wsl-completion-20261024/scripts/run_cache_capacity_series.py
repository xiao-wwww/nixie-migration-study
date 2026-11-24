"""Root-only, sequential fresh-process repeats of the frozen cache-aware pilot."""
import argparse, json, traceback
from pathlib import Path
import launcher as h
from run_cache_capacity import case, measured_calibration
from validate_cache_capacity import validate


def run(solo_paths, repeats=3):
    if repeats not in (1,2,3):
        raise ValueError('bounded series permits 1..3 fresh process repeats only')
    calibration = measured_calibration(solo_paths)
    identifier = h.stamp()+'-native-cache-aware-series'
    design = dict(series_id=identifier, repeats=repeats, width=10240, steps=32, jobs=2,
                  seeds=[x['seed'] for x in calibration['references']], calibration=calibration,
                  scope='Fresh processes repeat identical seed/workload; runtime variability only, not independent seed sampling.',
                  stop_rule='Stop after first source non-PASS or independent validation non-PASS; retain every attempted row.')
    h.save_json(h.ROOT/(identifier+'-design.json'),design)
    rows = []
    for repeat in range(repeats):
        path, source = case(solo_paths)
        try:
            report = validate(path)
        except Exception as error:
            report = dict(status='INCONCLUSIVE',error=repr(error),traceback=traceback.format_exc())
        h.save_json(path/'independent-cache-capacity-validation.json',report)
        h.mirror(path)
        rows.append(dict(repeat=repeat+1,path=str(path),run_id=path.name,source_status=source['status'],
                         validation_status=report['status'],arrival_to_all_done_s=source.get('arrival_to_all_done_s')))
        summary = dict(design=design,attempted=len(rows),planned=repeats,rows=rows,
                       status='PASS' if len(rows)==repeats and all(x['source_status']==x['validation_status']=='PASS' for x in rows) else 'INCOMPLETE_OR_FAILED')
        h.save_json(h.ROOT/(identifier+'-summary.json'),summary)
        h.save_json(h.MIRROR/(identifier+'-summary.json'),summary)
        if source['status'] != 'PASS' or report['status'] != 'PASS':
            break
    print(json.dumps(summary,indent=2),flush=True)
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--solo',type=Path,action='append',required=True)
    parser.add_argument('--repeats',type=int,default=3)
    args = parser.parse_args()
    summary = run(args.solo,args.repeats)
    raise SystemExit(0 if summary['status']=='PASS' else 1)
