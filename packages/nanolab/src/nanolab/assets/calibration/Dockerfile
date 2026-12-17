ARG BUILDER_IMAGE=golang:1.27
FROM ${BUILDER_IMAGE} AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY probe.go probe_test.go ./
RUN --network=none go test -mod=readonly ./... && \
    CGO_ENABLED=0 go build -mod=readonly -trimpath -ldflags="-s -w" -o /probe .
FROM scratch
COPY --from=build /probe /probe
USER 65534:65534
ENTRYPOINT ["/probe"]
