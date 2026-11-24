"""Three repeated automatic-pressure runs with the same inputs/configuration."""
from run_pilot import start,case

start(224)
for index in range(1,4):
    case(f'auto-cap224-repeat-{index}',cap=224,seconds=25)
print('THREE_AUTOMATIC_REPEATS_COMPLETE',flush=True)
