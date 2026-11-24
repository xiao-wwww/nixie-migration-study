import launcher as h
folder=h.ROOT/'runs/20261023-090038-403178-hybrid-cap288-r3'
h.save_json(folder/'external-intervention.json',dict(recorded_after_intervention_timestamp_ns=h.time.time_ns(),recorded_after_intervention_monotonic_ns=h.time.monotonic_ns(),signal_timestamp_ns=None,pids=[311844,311854],signal='SIGTERM',reason='Daemon had already emitted hybrid_failure after a 30 second migration coordinator timeout; clients remained paused. Root terminated only the two remaining clients belonging to this run.',observed_final_exit_codes=[0,1,1],claim='Failure retained; not included as a successful repetition'))
h.mirror(folder)
