"""Independent small-metadata checks for E5 formal admission evidence.

No pilot payloads are read here. The caller must bind these exact metadata bytes
to external manifest/case-freeze hashes. The raw validation receipt represents
the earlier complete six-pilot replay; all raw inputs are rehashed at batch end.
This pure function does not launch or authorize a new process.
"""
import re

MIB = 1024 ** 2
TRIPLETS = ((1, 'steady'), (2, 'burst'), (3, 'steady'), (1, 'burst'), (2, 'steady'), (3, 'burst'))
ORDER = {(1, 'steady'): ('wait', 'global', 'local'), (2, 'steady'): ('global', 'local', 'wait'),
         (3, 'steady'): ('local', 'wait', 'global'), (1, 'burst'): ('local', 'global', 'wait'),
         (2, 'burst'): ('global', 'wait', 'local'), (3, 'burst'): ('wait', 'local', 'global')}
PILOTS = {(1, p, s) for p in ('steady', 'burst') for s in ('wait', 'global', 'local')}


def need(value, message):
    if not value:
        raise ValueError(message)


def is_sha(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def identity(row):
    return row['repeat'], row['arrival'], row['strategy']


def validate(manifest, gates, receipt, design, freeze, profile, *,
             manifest_sha256, gates_sha256, receipt_sha256, profile_sha256,
             case_basename, whole_checker_sha256):
    """Return a metadata proof or raise; never silently discard a missing gate."""
    need(design['phase'] == 'formal' and design['formal_cases'] == 1,
         'Metadata formal gate cannot relabel a calibration or pilot')
    need(all(is_sha(x) for x in (manifest_sha256, gates_sha256, receipt_sha256,
                                 profile_sha256, whole_checker_sha256)), 'Invalid external metadata SHA')
    need(manifest['schema'] == 'e5-formal-batch-v1' and manifest['status'] == 'FROZEN_FORMAL_INPUTS'
         and manifest['phase'] == 'formal' and manifest['formal_launch_authorized'] is True
         and manifest['planned_cases'] == 18, 'Original formal plan is not externally frozen/authorized')
    expected_work = dict(A_requests=48, A_tokens_per_request=16, B_total_steps=64, C_total_steps=64,
                         A_B_seeds=[20, 21, 22], C_seeds=[120, 121, 122])
    need(manifest['fixed_workload'] == expected_work, 'Original formal work/seeds changed')
    policy = manifest['outcome_policy']
    need(policy['denominator'] == 18 and policy['replacements_allowed'] is False
         and policy['automatic_retries_allowed'] is False and policy['adaptive_parameters_allowed'] is False
         and policy['unique_attempt_per_case'] is True, 'Original denominator/no-replacement policy changed')
    planned = [(r, p, s) for r, p in TRIPLETS for s in ORDER[(r, p)]]
    cases = manifest['cases']
    need(len(cases) == 18 and [identity(row) for row in cases] == planned, 'Original fixed 18-cell order changed')
    need(len({row['root'] for row in cases}) == len({row['mirror_root'] for row in cases}) == 18,
         'Original roots are not unique')
    for ordinal, row in enumerate(cases, 1):
        repeat, arrival, strategy = identity(row)
        need(row['case_id'] == f'e5-formal-r{repeat}-{arrival}-{strategy}' and row['ordinal'] == ordinal
             and row['triplet_id'] == f'r{repeat}-{arrival}' and row['triplet_ordinal'] == (ordinal-1)//3+1
             and row['strategy_position'] == (ordinal-1)%3+1,
             'Original case/triplet identifier or position changed')
        need(row['seeds'] == dict(A=19+repeat, B=19+repeat, C=119+repeat)
             and row['input_freeze_sha256'] is None and row['input_freeze_binding'] == 'external_execution_receipt',
             'Seeds or acyclic future case-freeze binding changed')
    need(gates['schema'] == 'e5-preformal-gates-v1' and gates['status'] == 'PASS'
         and 'formal_manifest_sha256' not in gates and 'formal_manifest_sha256' not in receipt,
         'Aggregate leaf gate failed or contains a circular manifest binding')
    need(gates['raw_rehash_policy'] == 'once_before_gate_freeze_and_full_batch_end', 'Raw rehash policy changed')
    raw_binding = gates['raw_validation_receipt']
    raw_checker = raw_binding['checker_sha256']
    need(raw_binding['status'] == 'PASS' and raw_binding['sha256'] == receipt_sha256 and is_sha(raw_checker),
         'Externally frozen raw replay receipt binding differs')
    need(manifest['external_bindings']['preformal_gates']['sha256'] == gates_sha256
         and manifest['external_bindings']['raw_validation_checker_sha256'] == raw_checker
         and freeze['formal_manifest_sha256'] == manifest_sha256
         and freeze['formal_gates_sha256'] == gates_sha256
         and freeze['formal_raw_adapter_sha256'] == raw_checker,
         'Manifest/case-freeze/raw-adapter external identity chain differs')
    need(receipt['schema'] == 'e5-preformal-raw-validation-v1' and receipt['status'] == 'PASS'
         and receipt['formal_budget_eligible'] is True and receipt['checker_sha256'] == raw_checker
         and receipt['expected_pilots'] == receipt['verified_pilots'] == 6
         and not receipt['errors'] and not receipt['missing'], 'Independent complete raw six-pilot validation absent')
    need(is_sha(receipt['selection_sha256'])
         and all(gates[key] == receipt[key] for key in ('pilot_bindings', 'selection_sha256', 'budget_summary')),
         'Leaf gate does not exactly bind raw pilot, selection and budget evidence')
    need(receipt['dependency_sha256']['e5_cohort_audit_v10.py'] == whole_checker_sha256,
         'Raw pilot replay did not use this frozen whole-case checker')
    raw_inputs = receipt['raw_inputs_manifest']
    need(is_sha(raw_inputs['sha256']) and raw_inputs['path'] and type(raw_inputs['count']) is int
         and raw_inputs['count'] > 0, 'Original raw-input rehash manifest missing')
    common = dict(controller_sha256=design['script_sha256']['controller'], worker_sha256=design['script_sha256']['worker'],
                  script_sha256=design['script_sha256'],
                  build_manifest_sha256=design['build_manifest_sha256'], source_manifest_sha256=design['source_manifest_sha256'],
                  binary_sha256=design['binary_sha256'])
    need(set(common['script_sha256']) == {'controller', 'worker', 'role_checker', 'native_checker', 'formal_admission', 'restore_scheduler'}
         and all(is_sha(value) for value in common['script_sha256'].values()), 'All six executable/audit helper identities required')
    need(gates['identity'] == receipt['identity'] == common, 'Pilots and formal case use different final implementation')
    need(set(gates['profiles']) == set(receipt['profile_sha256']) == {'steady', 'burst'}, 'Both fixed arrival profiles required')
    for arrival, binding in gates['profiles'].items():
        need(binding['sha256'] == receipt['profile_sha256'][arrival]
             == manifest['external_bindings']['profiles'][arrival]['sha256'], 'Profile hash chain differs')
        preload = binding['cpu_preload']
        need(preload['status'] == 'PASS' and is_sha(preload['sha256']) and is_sha(preload['checker_sha256']),
             'Final-controller/profile CPU preload gate missing')
    for row in cases:
        binding = gates['profiles'][row['arrival']]
        need(row['profile_sha256'] == binding['sha256']
             and row['reference_audits'] == binding['reference_audits_by_repeat'][str(row['repeat'])],
             'An original formal cell has a different profile or Native reference')
    indexed = {}
    for section in ('correctness_pilots', 'scene_pilots'):
        rows = gates[section]
        need(len(rows) == 6 and {identity(row) for row in rows} == PILOTS, 'Leaf gate omitted or duplicated original pilot')
        indexed[section] = {identity(row): row for row in rows}
        for row in rows:
            need(row['case_id'] == 'e5-pilot-r1-' + row['arrival'] + '-' + row['strategy']
                 and row['status'] == 'PASS' and is_sha(row['sha256']) and is_sha(row['checker_sha256'])
                 and row['path'] and row['root'], 'Pilot gate identity/evidence missing or not PASS')
    bindings = receipt['pilot_bindings']
    need(len(bindings) == 6 and {identity(row) for row in bindings} == PILOTS, 'Raw replay lacks exact six original pilot identities')
    for row in bindings:
        key = identity(row)
        correctness, scene = indexed['correctness_pilots'][key], indexed['scene_pilots'][key]
        need(row['root'] == correctness['root'] == scene['root']
             and row['case_id'] == correctness['case_id'] == scene['case_id'], 'Pilot evidence mixes attempts')
        need(row['whole_report_sha256'] == correctness['sha256'] == scene['sha256']
             and correctness['checker_sha256'] == scene['checker_sha256'] == whole_checker_sha256,
             'Pilot scene/hard gate does not refer to the exact same audited attempt')
    budget = receipt['budget_summary']
    need(budget['status'] == 'PASS_ARITHMETIC_FROM_BOUND_RAW_ROWS'
         and budget['expected_pilots'] == budget['verified_pilots'] == 6
         and budget['rule'] == dict(pair_margin_bytes=24*MIB, role_margin_bytes=12*MIB,
                                   quota_rounding_bytes=2*MIB, cap_rounding_bytes=8*MIB), 'Fixed managed-budget proof or margins missing')
    cap, quotas, shm = profile['managed_mib']*MIB, {r: v*MIB for r, v in profile['quota_mib'].items()}, profile['shmem_mib']*MIB
    need(budget['selected_managed_cap_bytes'] == cap and budget['selected_role_quota_bytes'] == quotas
         and budget['selected_SHM_bytes'] == shm and budget['cap_reselected_after_pilots'] is False,
         'Formal profile silently resized after final pilots')
    need(budget['maximum_six_case_pair_upper_bytes'] + 24*MIB <= cap
         and all(v + 12*MIB <= quotas[r] for r, v in budget['maximum_six_case_role_reservation_bytes'].items()),
         'Full-six observed peaks do not retain fixed margins')
    migrations = budget['migration_cases']
    need(len(migrations) == 4 and {(r['arrival'], r['strategy']) for r in migrations}
         == {(p, s) for p in ('steady', 'burst') for s in ('global', 'local')}, 'Four independent migration pressure proofs required')
    for row in migrations:
        deficit = row['maximum_counterfactual_ABC_bytes'] - cap
        need(row['positive_deficit_lower_bytes'] == deficit and 0 < deficit <= row['B_exact_sealed_bytes']
             and shm > row['B_exact_sealed_bytes'] + 256*MIB and row['qualified_intervals'] > 0,
             'A migration pilot lacks positive same-window pressure covered by actual whole B')
    need(budget['minimum_four_case_counterfactual_ABC_lower_bytes']
         == min(r['maximum_counterfactual_ABC_bytes'] for r in migrations), 'Cross-four conservative lower aggregation differs')
    selected = [row for row in cases if row['case_id'] == design['case_id']]
    need(len(selected) == 1, 'Executed case is not one unique original formal cell')
    row = selected[0]
    need(identity(row) == (design['repeat'], design['A']['arrival'], design['strategy'])
         and row['seeds'] == design['seeds'] and row['root'].rstrip('/').split('/')[-1] == case_basename
         and row['profile_sha256'] == profile_sha256 == design['profile_sha256'], 'Executed original cell identity/root/profile differs')
    need(freeze['formal_case_id'] == design['case_id'], 'External input freeze belongs to another original case')
    return dict(status='PASS', scope='FORMAL_SMALL_METADATA_ONLY', original_cases=18, qualified_original_pilots=6,
                selected_case_id=design['case_id'], raw_validation_checker_sha256=raw_checker,
                raw_inputs_manifest=raw_inputs, final_batch_raw_rehash_still_required=True,
                no_per_case_pilot_payload_rehash=True, no_execution_authorized_here=True)
