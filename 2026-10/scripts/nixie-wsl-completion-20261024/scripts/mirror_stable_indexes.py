"""CPU-only mirror of completed root indices; excludes mutable runtime pointers."""
import hashlib,json
from pathlib import Path
import launcher as h

NAMES = ['exit-diagnosis-design.json','exit-diagnosis-summary.json',
         'exit-fix-verification-design.json','exit-fix-verification-summary.json',
         'capacity-calibration.json','capacity-gates-summary.json',
         'capacity-native-screening-design.json','capacity-native-screening-summary.json',
         'capacity-native-order-w8192.json','capacity-native-order-w10240.json','capacity-native-order-w12288.json',
         'capacity-boundary-design.json','capacity-boundary-solo-summary.json','capacity-smaller-shm-design.json',
         'capacity-upper-solo-design.json','capacity-upper-solo-summary.json',
         'capacity-hostfix-gates-design.json','capacity-hostfix-gates-summary.json',
         'capacity-backend-ready-gates-design.json','capacity-backend-ready-gates-summary.json',
         'mixed-native-screening-design.json','mixed-native-screening-summary.json',
         'overlap-native-summary.json','overlap-nixie-summary.json','cupti-suite-summary.json',
         '20261024-034853-113918-native-cache-aware-series-design.json',
         '20261024-034853-113918-native-cache-aware-series-summary.json']


def main():
    receipts=[]
    for name in NAMES:
        source,target=h.ROOT/name,h.MIRROR/name
        if not source.is_file():
            receipts.append(dict(path=name,status='MISSING_CANONICAL'));continue
        first=source.read_bytes();json.loads(first)
        if first!=source.read_bytes():
            raise RuntimeError('source changed during CPU snapshot: '+name)
        if target.exists() and target.read_bytes()!=first:
            raise RuntimeError('existing mirror differs; preserve it for explicit review: '+name)
        target.write_bytes(first)
        receipts.append(dict(path=name,status='IDENTICAL',bytes=len(first),sha256=hashlib.sha256(first).hexdigest()))
    report=dict(scope='Completed root design/summary JSON only; no current-daemon/build-manifest/source-final/final-state snapshot',files=receipts,
                status='PASS' if all(x['status']=='IDENTICAL' for x in receipts) else 'MISSING_ITEMS')
    for directory in [h.ROOT/'review',h.MIRROR/'review']:
        (directory/'stable-root-index-mirror.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(dict(status=report['status'],files=len(receipts))))


if __name__=='__main__':
    main()
