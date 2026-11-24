use crate::{
    ActivityUpdate, GpuMemoryFreeUpdate, Handshake, HandshakeResponse, MigrationArgs,
    MigrationResponse, SchedulingArgs,
};
use futures::future::{AbortHandle, Abortable};
use futures::{Sink, SinkExt, Stream, StreamExt, TryStreamExt};
use serde::{Deserialize, Serialize};
use std::future::Future;
use std::io;
use tarpc::transport::channel::ChannelError;
use tarpc::transport::channel::UnboundedChannel;
use thiserror::Error;

#[tarpc::service]
pub trait Daemon {
    async fn handshake(params: Handshake) -> Option<HandshakeResponse>;

    async fn notify_activity(params: ActivityUpdate);

    async fn notify_gpu_memory_free(params: GpuMemoryFreeUpdate);
}

// Services exposed by attached sidecars for applications
// Receive requests from the daemon
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ScheduleAck {
    pub protocol_version: u32,
    pub hybrid_max_active: Option<u32>,
    pub single_host_thread: bool,
    pub in_flight: usize,
    pub synchronized: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum BoundedScheduleAction { Probe, Disable, Enable }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BoundedScheduleArgs {
    pub session_id: String,
    pub operation_id: String,
    pub epoch: u64,
    pub action: BoundedScheduleAction,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BoundedScheduleAck {
    pub protocol_version: u32,
    pub session_id: String,
    pub operation_id: String,
    pub epoch: u64,
    pub pid: i32,
    pub device: i32,
    pub action: BoundedScheduleAction,
    pub was_running: bool,
    pub sequence: Option<u64>,
    pub active_leases: usize,
    pub sync_success: bool,
    pub default_stream_pending: Option<bool>,
    pub single_host_thread: bool,
    pub sealed_scope: String,
}

pub const BOUNDED_SCOPE: &str = "independent-default-stream-single-submit-v1";

pub fn bounded_token_valid(value: &str) -> bool {
    !value.is_empty() && value.len() <= 96
        && value.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

#[tarpc::service]
pub trait Sidecar {
    async fn migrate(params: MigrationArgs) -> MigrationResponse;

    async fn schedule(params: SchedulingArgs) -> Result<ScheduleAck, String>;

    /// Default-off sealed microbenchmark protocol, separate from normal scheduling.
    async fn bounded_schedule(params: BoundedScheduleArgs) -> Result<BoundedScheduleAck, String>;

    /// Separate opt-in E5 role/credit protocol; ordinary and E3/E4 paths are unchanged.
    async fn cohort_schedule(params: crate::cohort::GateRequest) -> Result<crate::cohort::GateAck, String>;
}

// -------------------------- multiplexing --------------------------
#[derive(Error, Debug)]
pub enum ChannelOrIoError {
    #[error("{0}")]
    ChannelError(#[from] ChannelError),
    #[error("{0}")]
    IoError(#[from] io::Error),
}

/// A tarpc message that can be either a request or a response.
#[derive(Serialize, Deserialize)]
pub enum TwoWayMessage<Req, Resp> {
    ClientMessage(tarpc::ClientMessage<Req>),
    Response(tarpc::Response<Resp>),
}

/// Returns two transports that multiplex over the given transport.
/// The first transport can be used by a server: it receives requests and sends back responses.
/// The second transport can be used by a client: it sends requests and receives back responses.
#[allow(clippy::type_complexity)]
pub fn rpc_multiplex_twoway<Req1, Resp1, Req2, Resp2, T>(
    transport: T,
) -> (
    UnboundedChannel<tarpc::ClientMessage<Req1>, tarpc::Response<Resp1>>,
    UnboundedChannel<tarpc::Response<Resp2>, tarpc::ClientMessage<Req2>>,
    impl Future<Output = ()> + Sized,
    impl Future<Output = ()> + Sized,
)
where
    T: Stream<Item = Result<TwoWayMessage<Req1, Resp2>, io::Error>>,
    T: Sink<TwoWayMessage<Req2, Resp1>, Error = io::Error>,
    T: Unpin + Send + 'static,
    Req1: Send + 'static,
    Resp1: Send + 'static,
    Req2: Send + 'static,
    Resp2: Send + 'static,
{
    let (server, server_ret) = tarpc::transport::channel::unbounded();
    let (client, client_ret) = tarpc::transport::channel::unbounded();
    let (mut server_sink, server_stream) = server.split();
    let (mut client_sink, client_stream) = client.split();
    let (transport_sink, mut transport_stream) = transport.split();

    let (abort_handle, abort_registration) = AbortHandle::new_pair();

    // Task for inbound message handling
    let inbound_handling = async move {
        let _: Result<(), ChannelOrIoError> = async move {
            while let Some(msg) = transport_stream.next().await {
                match msg? {
                    TwoWayMessage::ClientMessage(req) => server_sink.send(req).await?,
                    TwoWayMessage::Response(resp) => client_sink.send(resp).await?,
                }
            }
            Ok(())
        }
        .await;
        abort_handle.abort();
    };

    let abortable_sink_channel = Abortable::new(
        futures::stream::select(
            server_stream.map_ok(TwoWayMessage::Response),
            client_stream.map_ok(TwoWayMessage::ClientMessage),
        )
        .map_err(ChannelOrIoError::ChannelError),
        abort_registration,
    );

    // Task for outbound message handling
    let outbound_handling = async move {
        let _ = abortable_sink_channel
            .forward(transport_sink.sink_map_err(ChannelOrIoError::IoError))
            .await;
    };

    (server_ret, client_ret, inbound_handling, outbound_handling)
}
