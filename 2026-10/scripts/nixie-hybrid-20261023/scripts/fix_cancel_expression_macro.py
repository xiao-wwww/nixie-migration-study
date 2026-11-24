from pathlib import Path
p=Path('/home/biubiu/Nixie/src/daemon/src/runtime/migration/execution.rs')
t=p.read_text();start=t.index('macro_rules! with_cancel_rx_async {');end=t.index('\nmacro_rules! check_cancellation',start)
macro=t[start:end]
assert macro.count('($cancel_rx:expr, $body:expr) => {')==1
assert macro.endswith('    };\n}\n')
macro=macro.replace('($cancel_rx:expr, $body:expr) => {','($cancel_rx:expr, $body:expr) => {{')
macro=macro[:-len('    };\n}\n')]+'    }};\n}\n'
p.write_text(t[:start]+macro+t[end:])
print('CANCEL_EXPRESSION_MACRO_FIXED_SOURCE_FROZEN')
