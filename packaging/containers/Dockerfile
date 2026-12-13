# Metalite container image.
#
# Ships the lightweight Metalite core (python3 + biopython + the metalite
# package: binning, bin_refinement and reassemble_bins). Heavy tools live in the three conda environments
# (metalite-core, metalite-nn, metalite-checkm2) under envs/; layer them on top with the
# build args below, which keeps the base image small.
#
# Build the core image:
#   docker build -t metalite:core -f containers/Dockerfile .
#
# Build with one or more module environments layered in, e.g. binning:
#   docker build --build-arg MODULE_ENVS="envs/binning.yaml" \
#     -t metalite:binning -f containers/Dockerfile .

FROM mambaorg/micromamba:1.5-jammy

# Optional space-separated list of env YAMLs to install into the base env.
ARG MODULE_ENVS=""

USER root
WORKDIR /opt/metalite

# Copy the repository into the image.
COPY --chown=$MAMBA_USER:$MAMBA_USER . /opt/metalite

# Core runtime, from conda rather than pip so the compiled stack comes from one solver.
# Keep in step with [project].dependencies in pyproject.toml.
RUN micromamba install -y -n base -c conda-forge -c bioconda \
        "python>=3.13" "biopython>=1.79" "numpy>=1.20" "pandas>=1.3" \
        "matplotlib-base>=3.5" "seaborn>=0.11" "scipy>=1.7" "tqdm>=4.60" pip && \
    micromamba clean --all --yes

ARG MAMBA_DOCKERFILE_ACTIVATE=1
# Installs the metalite package and its `metalite` console command on PATH.
RUN pip install --no-cache-dir /opt/metalite

# Optionally layer in per-module tool environments.
RUN if [ -n "$MODULE_ENVS" ]; then \
        for env_file in $MODULE_ENVS; do \
            echo "Installing $env_file into base env" && \
            micromamba install -y -n base -f "/opt/metalite/$env_file" ; \
        done && \
        micromamba clean --all --yes ; \
    fi

USER $MAMBA_USER
ENTRYPOINT ["/usr/local/bin/_entrypoint.sh"]
CMD ["metalite", "--help"]
