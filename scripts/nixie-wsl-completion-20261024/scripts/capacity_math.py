"""CPU-only demand estimates. Estimates never replace measured residency."""
MIB = 1024 * 1024


def mlp_sizes(width, batch=128):
    if not isinstance(width, int) or width < 1 or not isinstance(batch, int) or batch < 1:
        raise ValueError('positive integer width and batch required')
    layers = [(784, width), (width, width), (width, 10)]
    counts = [i * o + o for i, o in layers]
    parameters = sum(counts)
    largest_weight = max(i * o for i, o in layers)
    return dict(width=width, batch=batch, parameters=parameters,
                layer_parameter_bytes=[4 * n for n in counts],
                parameter_bytes=4 * parameters,
                gradient_bytes=4 * parameters,
                adam_moment_bytes=8 * parameters,
                persistent_training_bytes=16 * parameters,
                largest_weight_bytes=4 * largest_weight,
                estimated_first_step_increment_bytes=12 * parameters + 4 * largest_weight + 64 * MIB,
                estimated_peak_bytes=16 * parameters + 4 * largest_weight + 64 * MIB,
                estimate_scope='FP32 model, gradients, two Adam moments, one largest-weight temporary, 64MiB allowance; context/library/allocator overhead NOT included; measured B0 required')


def safety_admission(free_gpu_bytes, free_ram_bytes, next_gpu_bytes=0, next_ram_bytes=0,
                     gpu_floor_bytes=1024*MIB, ram_floor_bytes=1536*MIB):
    values = [free_gpu_bytes, free_ram_bytes, next_gpu_bytes, next_ram_bytes, gpu_floor_bytes, ram_floor_bytes]
    if any(not isinstance(v, int) or v < 0 for v in values):
        raise ValueError('all byte quantities must be nonnegative integers')
    reasons = []
    if free_gpu_bytes - next_gpu_bytes < gpu_floor_bytes:
        reasons.append('GPU_SAFETY_FLOOR')
    if free_ram_bytes - next_ram_bytes < ram_floor_bytes:
        reasons.append('RAM_SAFETY_FLOOR')
    return dict(admit=not reasons, reasons=reasons,
                projected_free_gpu_bytes=free_gpu_bytes-next_gpu_bytes,
                projected_free_ram_bytes=free_ram_bytes-next_ram_bytes)


def pressure_proxy(solo_peaks, experimental_capacity_bytes):
    if experimental_capacity_bytes <= 0 or not solo_peaks or any(v < 0 for v in solo_peaks):
        raise ValueError('positive capacity and nonempty nonnegative peaks required')
    return dict(rho=sum(solo_peaks)/experimental_capacity_bytes,
                numerator=sum(solo_peaks), denominator=experimental_capacity_bytes,
                scope='sum of independently measured solo incremental physical peaks; peaks need not coincide')
