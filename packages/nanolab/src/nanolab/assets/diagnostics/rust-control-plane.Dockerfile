# The Rust control plane, built from the soak's frozen source snapshot.
# nanolab.tasks.soak.build_observation instruments the `cargo` step.
FROM rust:1.100.1-trixie@sha256:d8efef4176c256ac3b3a94cb964ce570e37906df5a818b4e8a0993a886b5932f AS builder
ARG MODULES
WORKDIR /src
COPY . .
# A distribution build demands a clean Git tree and the snapshot carries no
# history: this commit only satisfies xtask. The snapshot fingerprint in the
# build receipt is what identifies the source.
RUN git init -q && git add -A && git -c user.name=nanolab -c user.email=nanolab@invalid commit -qm snapshot
# xtask resolves the selected modules offline.
RUN cargo fetch --locked
RUN cargo run --locked -p xtask -- build --modules "$MODULES" --profile release --output /out
RUN mkdir -p /rootfs/bin /scratch && cp /out/nanofaas-control-plane /rootfs/bin/nanofaas && sh scripts/stage-control-plane-rootfs.sh /rootfs /scratch
FROM scratch
COPY --from=builder /rootfs/ /
ENTRYPOINT ["/bin/nanofaas", "--listen=0.0.0.0:8080", "--management-listen=0.0.0.0:8081", "--nanofaas.registry.path=/var/lib/nanofaas/functions.json"]
