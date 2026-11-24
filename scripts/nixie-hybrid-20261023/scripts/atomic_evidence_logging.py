from pathlib import Path
repo=Path('/home/biubiu/Nixie')
scripts=Path(__file__).resolve().parent
p=repo/'src/sidecar/src/utils.rs';s=p.read_text()
needle='pub(crate) fn trace_launch_event('
assert s.count(needle)==1
s=s.replace(needle,'''// Build a complete record before writing. Formatting directly into stderr can
// interleave individual fragments with the Python workload's shared log fd.
pub(crate) fn trace_record(record: String) {
    use std::io::Write;
    let line = record + "\\n";
    let _ = std::io::stderr().lock().write_all(line.as_bytes());
}

pub(crate) fn trace_launch_event(''')
old='    eprintln!("{{\\"event_type\\":\\"{}\\",\\"source\\":\\"sidecar\\",\\"kind\\":'
assert old in s
s=s.replace(old,old.replace('eprintln!','trace_record(format!'),1)
s=s.replace('std::process::id(), wall, now, duration);','std::process::id(), wall, now, duration));',1)
p.write_text(s)
p=repo/'src/sidecar/src/schedule/mod.rs';s=p.read_text()
needle='        eprintln!("{{\\"event_type\\":\\"{}\\",\\"source\\":\\"sidecar\\",\\"pid\\":'
assert s.count(needle)==1
s=s.replace(needle,needle.replace('eprintln!','crate::utils::trace_record(format!'))
s=s.replace('event, std::process::id(), now, sequence, in_flight, sync_success);','event, std::process::id(), now, sequence, in_flight, sync_success));',1)
p.write_text(s)
p=scripts/'workload.py';s=p.read_text()
needle='        print(json.dumps(record, sort_keys=True, allow_nan=False), flush=True)'
assert s.count(needle)==1
s=s.replace(needle,'''        line=(json.dumps(record, sort_keys=True, allow_nan=False)+"\\n").encode("utf-8")
        written=os.write(sys.stdout.fileno(),line)
        if written!=len(line):
            raise OSError("Incomplete experiment event write")''')
p.write_text(s)
p=scripts/'run_hybrid.py';s=p.read_text().replace("cohort='hybrid-v2-spill-close-race-fixed'","cohort='hybrid-v3-atomic-evidence'");p.write_text(s)
print('Atomic complete-record logging patch applied')
