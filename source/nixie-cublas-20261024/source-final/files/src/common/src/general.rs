use std::future::Future;

use tokio::sync::mpsc;

pub struct CallFuture<R> {
    rx: mpsc::Receiver<R>,
}

impl<R> Future for CallFuture<R> {
    type Output = Option<R>;

    fn poll(
        mut self: std::pin::Pin<&mut Self>,
        cx: &mut std::task::Context<'_>,
    ) -> std::task::Poll<Option<R>> {
        self.rx.poll_recv(cx)
    }
}

impl<R> CallFuture<R> {
    pub fn wait_blocking(mut self) -> Option<R> {
        self.rx.blocking_recv()
    }
}

pub struct CallParameter<P, R> {
    pub param: P,
    ret_tx: mpsc::Sender<R>,
}

impl<P: std::fmt::Debug, R> std::fmt::Debug for CallParameter<P, R> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("CallParameter")
            .field("param", &self.param)
            .finish()
    }
}

impl<P, R> CallParameter<P, R> {
    pub fn new(param: P) -> (Self, CallFuture<R>) {
        let (tx, rx) = mpsc::channel(1);
        let param = Self { param, ret_tx: tx };
        let future = CallFuture { rx };
        (param, future)
    }

    pub fn ret(self, ret: R) {
        // should not panic
        self.ret_tx.try_send(ret).unwrap()
    }

    pub fn into_parts(self) -> (P, CallReturnChannel<R>) {
        let ret_channel = CallReturnChannel { tx: self.ret_tx };
        (self.param, ret_channel)
    }

    pub fn from_parts(param: P, ret_channel: CallReturnChannel<R>) -> Self {
        Self {
            param,
            ret_tx: ret_channel.tx,
        }
    }
}

pub struct CallReturnChannel<R> {
    tx: mpsc::Sender<R>,
}
impl<R> CallReturnChannel<R> {
    pub fn ret(self, ret: R) -> Result<(), mpsc::error::TrySendError<R>> {
        // should not panic
        self.tx.try_send(ret)
    }
}

pub fn pretty_size<T>(size_in_bytes: T) -> String
where
    T: Into<u64>,
{
    let units = ["B", "KiB", "MiB", "GiB"];
    let mut size = Into::<u64>::into(size_in_bytes) as f64;
    let mut unit = 0;
    while size >= 1024.0 && unit < units.len() - 1 {
        size /= 1024.0;
        unit += 1;
    }
    format!("{:.2} {}", size, units[unit])
}


/// Conservative Linux liveness check: zombies have already released GPU data.
pub fn process_is_alive(pid: i32) -> bool {
    match std::fs::read_to_string(format!("/proc/{}/stat", pid)) {
        Ok(stat) => stat.rsplit_once(')').is_none_or(|(_, rest)| {
            !matches!(rest.split_whitespace().next(), Some("Z" | "X"))
        }),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => false,
        Err(_) => true,
    }
}

#[cfg(test)]
mod process_liveness_tests {
    #[test]
    fn current_process_lives_and_nonexistent_pid_does_not() {
        assert!(super::process_is_alive(std::process::id() as i32));
        assert!(!super::process_is_alive(i32::MAX));
    }
}


pub fn monotonic_timestamp_ns() -> Option<u64> {
    let mut clock = nix::libc::timespec { tv_sec: 0, tv_nsec: 0 };
    let result = unsafe { nix::libc::clock_gettime(nix::libc::CLOCK_MONOTONIC, &mut clock) };
    (result == 0).then_some(clock.tv_sec as u64 * 1_000_000_000 + clock.tv_nsec as u64)
}

pub fn event_trace_enabled() -> bool {
    static ENABLED: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *ENABLED.get_or_init(|| std::env::var("NIXIE_EVENT_TRACE").as_deref() == Ok("1"))
}
