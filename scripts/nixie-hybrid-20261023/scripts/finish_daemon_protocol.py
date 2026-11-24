from pathlib import Path
repo=Path('/home/biubiu/Nixie')
def change(old,new):
    p=repo/'src/daemon/src/runtime/schedule/scheduler.rs';text=p.read_text()
    assert text.count(old)==1,(text.count(old),old[:100])
    p.write_text(text.replace(old,new))
change('''            Ok(value) => {
                let parsed=value.parse::<usize>().expect("Hybrid slot count must be 1 or 2");
                assert!((1..=2).contains(&parsed),"Hybrid slot count must be 1 or 2");parsed
            },''','''            Ok(value) => match value.as_str() {
                "1" => 1, "2" => 2,
                _ => panic!("Hybrid slot count must be exactly 1 or 2"),
            },''')
change('''JoinHandle<Result<Result<(), String>, tarpc::client::RpcError>>''',
       '''JoinHandle<Result<Result<nixie_common::rpc::ScheduleAck, String>, tarpc::client::RpcError>>''')
change('''            Ok(inner)=>inner.map_err(ScheduleError::Unavailable),''','''            Ok(inner)=>inner.map_err(ScheduleError::Unavailable).and_then(|ack| {
                let expected=std::env::var("NIXIE_HYBRID_MAX_ACTIVE").ok().and_then(|value|value.parse::<u32>().ok());
                if ack.protocol_version!=1 || ack.hybrid_max_active!=expected || !ack.single_host_thread
                    || (disabling && (!ack.synchronized || ack.in_flight!=0)) {
                    return Err(ScheduleError::Unavailable(format!("Hybrid sidecar capability/synchronization acknowledgement mismatch: {:?}",ack)));
                }
                Ok(())
            }),''')
change('''{"paused_pid":pid,"explicit_disable_confirmed":true}''',
       '''{"paused_pid":pid,"explicit_disable_confirmed":true,"os_confirmed_dead":!nixie_common::general::process_is_alive(pid)}''')
change('''        if let Err(error)=Self::hybrid_schedule_rpc(pid,&client,SchedulingArgs::Enable).await {''','''        // Probe the protocol while this incoming client is still paused.
        // A legacy/misconfigured client must never receive a first Hybrid Enable.
        Self::hybrid_schedule_rpc(pid,&client,SchedulingArgs::Disable).await?;
        if let Err(error)=Self::hybrid_schedule_rpc(pid,&client,SchedulingArgs::Enable).await {''')
print('HYBRID_ACK_AND_CONFIGURATION_VALIDATED')
