"""Pure arithmetic for the predeclared E5 six-pilot managed-capacity gate.

Inputs must first be reconstructed from independently bound complete raw
pilots. This module performs no I/O and never authorizes an experiment.
"""
MIB = 1024 ** 2
IDENTITIES = {(1, a, s) for a in ('steady', 'burst') for s in ('wait', 'global', 'local')}
RULE = dict(pair_margin_bytes=24*MIB, role_margin_bytes=12*MIB,
            quota_rounding_bytes=2*MIB, cap_rounding_bytes=8*MIB)


def need(condition, message):
    if not condition:
        raise ValueError(message)


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def ceil_to(value, unit):
    need(integer(value, 1) and integer(unit, 1), 'Invalid positive aligned byte count')
    return ((value + unit - 1) // unit) * unit


def candidate_formula(role_peaks, pair_upper):
    need(set(role_peaks) == {'A', 'B', 'C'} and all(integer(v, 1) for v in role_peaks.values()),
         'All three actual managed reservation peaks required')
    quotas = {r: ceil_to(v + RULE['role_margin_bytes'], RULE['quota_rounding_bytes'])
              for r, v in role_peaks.items()}
    cap = ceil_to(max(pair_upper + RULE['pair_margin_bytes'], quotas['A'] + max(quotas['B'], quotas['C'])),
                  RULE['cap_rounding_bytes'])
    return dict(selected_managed_cap_bytes=cap, selected_role_quota_bytes=quotas)


def validate_calibration_selection(selection, calibration_rows):
    """Selection is fixed from the two original global/local calibrations."""
    need(len(calibration_rows) == 2 and {r['strategy'] for r in calibration_rows} == {'global', 'local'},
         'Both original calibration strategies required')
    need(selection['schema'] == 'e5-prospective-budget-selection-v1'
         and selection['status'] == 'CANDIDATE_SELECTED_PENDING_SIX_PILOTS'
         and selection['formal_eligible'] is False and selection['final_pilots_complete'] is False,
         'Candidate selection history must remain prospective and unchanged')
    need(all(selection[k] == v for k, v in RULE.items()), 'Predeclared margins or alignment changed')
    peaks = {role: max(r['role_reservation_upper_bytes'][role] for r in calibration_rows) for role in ('A', 'B', 'C')}
    pair = max(max(r['pair_conservative_upper_bytes'].values()) for r in calibration_rows)
    lower = min(r['maximum_counterfactual_ABC_bytes'] for r in calibration_rows)
    expected = candidate_formula(peaks, pair)
    need(selection['role_reservation_upper_bytes'] == peaks
         and selection['pair_conservative_upper_bytes'] == pair
         and selection['full_managed_resident_counterfactual_lower_bytes'] == lower,
         'Recorded selection inputs differ from the two independent raw calibrations')
    need(all(selection[k] == value for k, value in expected.items()), 'Candidate does not follow predeclared formula')
    return expected


def evaluate_six_pilots(rows, selection):
    """Check frozen profile against all six observations; never resize to fit."""
    need(len(rows) == 6 and {(r['repeat'], r['arrival'], r['strategy']) for r in rows} == IDENTITIES,
         'Exact six original final-profile pilot denominator required')
    need(all(selection[k] == v for k, v in RULE.items()), 'Predeclared budget rule changed')
    cap, quotas = selection['selected_managed_cap_bytes'], selection['selected_role_quota_bytes']
    shm = selection['selected_SHM_bytes']
    need(integer(cap, 1) and cap % (8*MIB) == 0 and set(quotas) == {'A', 'B', 'C'}
         and all(integer(q, 1) and q % (2*MIB) == 0 for q in quotas.values()),
         'Invalid selected aligned managed cap or role quotas')
    need(max(quotas['A'] + quotas[r] for r in ('B', 'C')) <= cap, 'Core pair-credit ceiling exceeds selected cap')
    need(selection['strict_SHM_reserve_bytes'] == 256*MIB and integer(shm, 1), 'SHM reserve changed')
    maximum_pair, role_peaks, migrations = 0, dict(A=0, B=0, C=0), []
    for row in rows:
        need(row['complete_work'] == dict(A_requests=48, A_tokens_per_request=16, B_total_steps=64, C_total_steps=64),
             'Incomplete original application workload')
        need(row['hard_status'] == row['scene_status'] == 'PASS', 'A pilot hard failure or scene miss cannot be waived')
        need(row['managed_budget_bytes'] == cap and row['quota_bytes'] == quotas and row['shmem_bytes'] == shm,
             'Pilot did not use the exact frozen candidate budget')
        pair = row['pair_conservative_upper_bytes']
        role = row['role_reservation_upper_bytes']
        need(set(pair) == {'AB', 'AC', 'AB_restore'} and all(integer(v, 1) for v in pair.values())
             and set(role) == {'A', 'B', 'C'} and all(integer(v, 1) for v in role.values()),
             'Complete full-lifecycle pair and role upper bounds required')
        need(pair == {'AB': role['A'] + role['B'], 'AC': role['A'] + role['C'], 'AB_restore': role['A'] + role['B']},
             'Pair conservative bound must include complete role lifecycles, including wait B tail')
        maximum_pair = max(maximum_pair, max(pair.values()))
        for name in role_peaks:
            role_peaks[name] = max(role_peaks[name], role[name])
            need(role[name] + 12*MIB <= quotas[name], 'Final pilot exhausted its fixed role margin')
        need(max(pair.values()) + 24*MIB <= cap, 'Final pilot exhausted the fixed pair margin')
        if row['strategy'] == 'wait':
            need(row.get('maximum_counterfactual_ABC_bytes') is None, 'Wait does not supply a simultaneous retained ABC bound')
            continue
        lower, payload = row['maximum_counterfactual_ABC_bytes'], row['B_exact_sealed_bytes']
        need(integer(lower, 1) and integer(payload, 1) and row['qualified_intervals'] > 0,
             'Migration pilot lacks qualified common interval')
        need(row['positive_whole_B_both_directions'] is True, 'Complete whole-B roundtrip required')
        need(0 < lower - cap <= payload, 'No positive proven full-training deficit covered by actual B reclaim')
        need(shm > payload + 256*MIB, 'Strict SHM whole-B plus fixed reserve not met')
        migrations.append(dict(arrival=row['arrival'], strategy=row['strategy'],
            maximum_counterfactual_ABC_bytes=lower, B_exact_sealed_bytes=payload,
            positive_deficit_lower_bytes=lower-cap, qualified_intervals=row['qualified_intervals']))
    need(len(migrations) == 4, 'Four migration pilots independently required')
    return dict(status='PASS_ARITHMETIC_FROM_BOUND_RAW_ROWS', expected_pilots=6, verified_pilots=6,
                selected_managed_cap_bytes=cap, selected_role_quota_bytes=quotas, selected_SHM_bytes=shm,
                maximum_six_case_pair_upper_bytes=maximum_pair, maximum_six_case_role_reservation_bytes=role_peaks,
                minimum_four_case_counterfactual_ABC_lower_bytes=min(r['maximum_counterfactual_ABC_bytes'] for r in migrations),
                migration_cases=migrations, rule=RULE, physical_GPU_OOM_claim=False,
                counterfactual_is_actual_ABC_execution=False, cap_reselected_after_pilots=False)
