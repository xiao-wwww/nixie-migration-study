import pathlib
import re
import subprocess

site = pathlib.Path('/home/biubiu/nixie-test-venv/lib/python3.10/site-packages')
output = pathlib.Path('/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-hybrid-20261023/cublas-symbol-audit.txt')
libraries = [site / 'torch/lib/libtorch_cuda.so', site / 'nvidia/cublas/lib/libcublas.so.12', site / 'nvidia/cublas/lib/libcublasLt.so.12']
pattern = re.compile(r'cublas(?:Sgemm|GemmEx|LtMatmul)|cudaLaunch|cuLaunch|cuGetProcAddress|dlsym|dlopen')
with output.open('w') as stream:
    for library in libraries:
        stream.write(f'\nLIBRARY {library}\n')
        result = subprocess.run(['nm', '-D', '--undefined-only', str(library)], capture_output=True, text=True)
        stream.write(f'nm_exit={result.returncode}\n')
        for line in result.stdout.splitlines():
            if pattern.search(line):
                stream.write(line + '\n')
        if result.stderr:
            stream.write(result.stderr)
    library = libraries[0]
    result = subprocess.run(['nm', '-D', '--defined-only', str(library)], capture_output=True, text=True)
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) != 3 or 'gemm' not in fields[-1] or 'blas' not in fields[-1]:
            continue
        symbol = fields[-1]
        readable = subprocess.run(['c++filt', symbol], capture_output=True, text=True).stdout.strip()
        if 'gemm<float' not in readable and 'gemm_internal<float' not in readable:
            continue
        stream.write(f'\nFUNCTION {readable}\nMANGLED {symbol}\n')
        disasm = subprocess.run(['objdump', '-d', '--disassemble=' + symbol, str(library)], capture_output=True, text=True)
        for asm in disasm.stdout.splitlines():
            if 'call' in asm or 'jmp' in asm:
                stream.write(asm + '\n')
    for library in libraries[1:]:
        stream.write(f'\nDRIVER LOOKUP STRINGS {library}\n')
        result = subprocess.run(['strings', '-a', str(library)], capture_output=True, text=True)
        for line in result.stdout.splitlines():
            if re.fullmatch(r'(?:cu(?:GetProcAddress|LaunchKernel|LaunchKernelEx|LaunchCooperativeKernel|CtxSynchronize)|cudaLaunchKernel)(?:_v\d+|_ptsz)?', line):
                stream.write(line + '\n')
print(output)
print(output.read_text())
