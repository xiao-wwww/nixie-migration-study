//! Handshake-time E5 identity gate, shared with the serialized scheduler.
use nixie_common::cohort::{self,Config,Role,Phase};
use std::{collections::BTreeSet,sync::{Mutex,OnceLock}};
#[derive(Default)]
struct Registry {config:Option<Config>,phase:Option<Phase>,connected:BTreeSet<Role>,failure:Option<String>}
static REGISTRY:OnceLock<Mutex<Registry>>=OnceLock::new();
fn registry()->&'static Mutex<Registry> {REGISTRY.get_or_init(||Mutex::new(Registry::default()))}
pub(super) fn initialize(config:Config)->Result<(),String> {
    let mut state=registry().lock().unwrap();
    if state.config.is_some() || state.failure.is_some() {return Err("E5 registry already opened or failed".into());}
    state.config=Some(config);state.phase=Some(Phase::LoadingAB);Ok(())
}
pub(super) fn publish(phase:Phase) {registry().lock().unwrap().phase=Some(phase);}
pub(super) fn failure()->Option<String> {registry().lock().unwrap().failure.clone()}
pub(crate) fn fail(reason:String) {let mut state=registry().lock().unwrap();state.failure=Some(reason);state.phase=Some(Phase::Failed);}
pub(crate) fn authorize_handshake(pid:i32)->Result<(),String> {
    if !cohort::enabled() {return Ok(());}
    let mut state=registry().lock().unwrap();
    let result:Result<(),String>=(|| {
        if state.failure.is_some() {return Err("E5 handshake after permanent failure".into());}
        let config=state.config.as_ref().ok_or("E5 handshake before Open")?;
        let role=config.role_for(pid).ok_or("unknown fourth/unenrolled E5 client")?;
        let id=&config.roles[&role];cohort::check_identity(id)?;
        let phase=state.phase.ok_or("E5 registry phase absent")?;
        let allowed=match role {
            Role::A|Role::B=>phase==Phase::LoadingAB,
            Role::C=>phase==Phase::ACRunning,
        };
        if !allowed || state.connected.contains(&role) {return Err("premature/repeated/late E5 handshake".into());}
        state.connected.insert(role);Ok(())
    })();
    if let Err(error)=&result {state.failure=Some(error.clone());state.phase=Some(Phase::Failed);}
    result
}
