# Hue (amd64 only; runs under emulation on Apple silicon). Its Polars build requires AVX/AVX2, which the
# Rosetta emulation lacks (Hue dies with "Illegal instruction"); polars-lts-cpu is the same version and the
# same `polars` module without those CPU requirements.
FROM gethue/hue:20261127-140101
RUN ./build/env/bin/pip uninstall -y polars && ./build/env/bin/pip install --no-cache-dir polars-lts-cpu==1.8.2
