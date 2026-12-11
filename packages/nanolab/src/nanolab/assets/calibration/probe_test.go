package main

import (
    "context"
    "testing"
    "github.com/miciav/nanofaas/function-sdk-go/nanofaas"
)

func TestBoundsAndMeasuredHandler(t *testing.T) {
    if _, err := handle(context.Background(), nanofaas.InvocationRequest{Input: map[string]any{"iterations": -1.0}}); err == nil { t.Fatal("negative work accepted") }
    output, err := handle(context.Background(), nanofaas.InvocationRequest{Input: map[string]any{"iterations": 100.0, "working_set_bytes": 1024.0, "io_delay_ms": 0.0}})
    if err != nil { t.Fatal(err) }
    if output.(map[string]any)["service_ms"].(float64) <= 0 || active.Load() != 0 { t.Fatal("invalid physical measurement") }
}
