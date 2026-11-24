pub const HANDLE_NUM: usize = 40960;
pub const MAX_GPUS: usize = 8;

// GPU physical memory allocation constants
pub const MIN_ALLOCATION_SIZE: usize = 2 * 1024 * 1024;
pub const MAX_ALLOCATION_SIZE: usize = 128 * 1024 * 1024;

pub const CUDA_CONTROL_PLANE_RESERVATION_SIZE: usize = 256 * 1024 * 1024;
pub const CUDA_PROCESS_RESERVATION_SIZE: usize = 768 * 1024 * 1024;

/// Experimental per-GPU, cross-process VMM residency budget. This is separate
/// from each process's logical allocation cap. Absent means original behavior.
pub fn experimental_residency_budget() -> Option<u64> {
    static BUDGET: std::sync::OnceLock<Option<u64>> = std::sync::OnceLock::new();
    *BUDGET.get_or_init(|| std::env::var("NIXIE_RESIDENCY_BUDGET_MIB").ok().map(|raw| {
        parse_residency_budget(&raw).expect("NIXIE_RESIDENCY_BUDGET_MIB must be an even integer from 64 through 4096")
    }))
}

fn parse_residency_budget(raw: &str) -> Result<u64, ()> {
    let mib = raw.parse::<u64>().map_err(|_| ())?;
    if !(64..=4096).contains(&mib) || mib % 2 != 0 { return Err(()); }
    Ok(mib * 1024 * 1024)
}

/// Physical free space retains its original 256 MiB safety margin. The tiny
/// experimental managed budget does not lose this margin a second time.
pub fn residency_eviction_bytes(requested: u64, physical_free: u64, managed_headroom: u64) -> u64 {
    let safe_free = physical_free.saturating_sub(2 * MAX_ALLOCATION_SIZE as u64);
    requested.saturating_sub(safe_free.min(managed_headroom))
}

#[cfg(test)]
mod residency_tests {
    use super::*;
    const M: u64 = 1024 * 1024;
    #[test]
    fn budget_input_is_bounded_and_aligned() {
        assert_eq!(parse_residency_budget("256"), Ok(256*M));
        for raw in ["", "0", "63", "65", "4098", "256m", "-1"] {
            assert_eq!(parse_residency_budget(raw), Err(()));
        }
    }
    #[test]
    fn admission_preserves_physical_margin_and_uses_budget_headroom() {
        assert_eq!(residency_eviction_bytes(32*M, 4096*M, 56*M), 0);
        assert_eq!(residency_eviction_bytes(80*M, 4096*M, 56*M), 24*M);
        assert_eq!(residency_eviction_bytes(16*M, 4096*M, 0), 16*M);
        assert_eq!(residency_eviction_bytes(16*M, 264*M, 100*M), 8*M);
        assert_eq!(residency_eviction_bytes(16*M, 200*M, 100*M), 16*M);
    }
}
