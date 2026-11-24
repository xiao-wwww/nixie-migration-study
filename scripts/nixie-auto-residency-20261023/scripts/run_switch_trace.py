"""CPU-clock switching decomposition; device first-kernel time remains separate."""
from run_pilot import start,case,h

start()
case('switch-events-off-regression',mode='correctness',seconds=3)
start(224)
for repeat in range(1,4):
    case(f'switch-trace-cap224-r{repeat}',cap=224,seconds=18)
print('SWITCH_TRACE_THREE_CASES_COMPLETE',flush=True)
