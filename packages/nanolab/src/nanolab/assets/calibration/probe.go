// Calibration fixture using the real NanoFaaS SDK; all work is bounded.
package main

import (
    "context"
    "encoding/json"
    "fmt"
    "io"
    "log"
    "net/http"
    "regexp"
    "os"
    "runtime"
    "strconv"
    "strings"
    "sync/atomic"
    "time"

    "github.com/miciav/nanofaas/function-sdk-go/nanofaas"
)

var active, peak atomic.Int64
var ioClient = &http.Client{Timeout: 3 * time.Second}

func spin(n int) uint64 {
    x := uint64(0x12345678)
    for i := 0; i < n; i++ { x ^= x << 13; x ^= x >> 7; x ^= x << 17 }
    return x
}

func number(input map[string]any, key string, max int) (int, error) {
    v, ok := input[key].(float64)
    if !ok || v < 0 || v > float64(max) || v != float64(int(v)) { return 0, fmt.Errorf("invalid %s", key) }
    return int(v), nil
}

func handle(ctx context.Context, req nanofaas.InvocationRequest) (any, error) {
    input, ok := req.Input.(map[string]any)
    if !ok { return nil, fmt.Errorf("input must be an object") }
    iterations, err := number(input, "iterations", 100000000); if err != nil { return nil, err }
    size, err := number(input, "working_set_bytes", 16777216); if err != nil { return nil, err }
    delay, err := number(input, "io_delay_ms", 1000); if err != nil { return nil, err }
    start := time.Now()
    n := active.Add(1); defer active.Add(-1)
    for { old := peak.Load(); if n <= old || peak.CompareAndSwap(old, n) { break } }
    memory := make([]byte, size)
    for i := range memory { memory[i] = byte(i) }
    checksum := uint64(0)
    for remaining := iterations; remaining > 0; {
        if err := ctx.Err(); err != nil { return nil, err }
        chunk := min(remaining, 100000); checksum ^= spin(chunk); remaining -= chunk
    }
    ioDuration := time.Duration(0)
    if delay > 0 {
        begin := time.Now()
        request, err := http.NewRequestWithContext(ctx, "GET", os.Getenv("CALIBRATION_IO_URL")+"/?ms="+strconv.Itoa(delay), nil)
        if err != nil { return nil, err }
        response, err := ioClient.Do(request); if err != nil { return nil, err }
        _, readErr := io.Copy(io.Discard, io.LimitReader(response.Body, 1024)); response.Body.Close()
        if response.StatusCode != 200 || readErr != nil { return nil, fmt.Errorf("I/O dependency failed") }
        ioDuration = time.Since(begin)
    }
    if len(memory) > 0 { checksum += uint64(memory[len(memory)-1]) }
    runtime.KeepAlive(memory)
    return map[string]any{"service_ms": float64(time.Since(start).Nanoseconds())/1e6, "io_ms": float64(ioDuration.Nanoseconds())/1e6, "checksum": checksum}, nil
}

func sample(w http.ResponseWriter, r *http.Request) {
    if r.Method == "POST" { if active.Load() != 0 { http.Error(w, "busy", 409); return }; peak.Store(0) }
    values := map[string]any{"active": active.Load(), "max_active": peak.Load()}
    for _, file := range []string{"cpu.stat", "cpu.max", "memory.current", "memory.peak", "memory.events", "memory.max", "memory.swap.max", "cpuset.cpus.effective"} {
        data, err := os.ReadFile("/sys/fs/cgroup/"+file)
        if err != nil { http.Error(w, err.Error(), 500); return }
        values[file] = strings.TrimSpace(string(data))
    }
    data, err := os.ReadFile("/proc/stat"); if err == nil { values["guest_stat"] = string(data) }
    w.Header().Set("Content-Type", "application/json")
    json.NewEncoder(w).Encode(values)
}

func main() {
    if len(os.Args) > 1 && os.Args[1] == "bench" {
        spin(10000000)
        timings := []float64{}
        for i := 0; i < 7; i++ { start := time.Now(); checksum := spin(100000000); timings = append(timings, time.Since(start).Seconds()); runtime.KeepAlive(checksum) }
        json.NewEncoder(os.Stdout).Encode(timings); return
    }
    if len(os.Args) > 1 && os.Args[1] == "io" {
        http.HandleFunc("/sample", func(w http.ResponseWriter, r *http.Request) {
            target := r.URL.Query().Get("target")
            if !strings.HasPrefix(target, os.Getenv("CALIBRATION_NAMESPACE")+"-") || !regexp.MustCompile(`^[a-z0-9-]+$`).MatchString(target) { http.Error(w, "invalid target", 400); return }
            req, err := http.NewRequestWithContext(r.Context(), r.Method, "http://"+target+":8082/sample", nil)
            if err != nil { http.Error(w, err.Error(), 500); return }
            response, err := ioClient.Do(req)
            if err != nil { http.Error(w, err.Error(), 502); return }
            defer response.Body.Close()
            w.Header().Set("Content-Type", "application/json"); w.WriteHeader(response.StatusCode)
            io.Copy(w, io.LimitReader(response.Body, 65536))
        })
        http.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
            delay, err := strconv.Atoi(r.URL.Query().Get("ms")); if err != nil || delay < 0 || delay > 1000 { http.Error(w, "bad delay", 400); return }
            select { case <-time.After(time.Duration(delay)*time.Millisecond): fmt.Fprint(w, "ok"); case <-r.Context().Done(): }
        })
        log.Fatal(http.ListenAndServe(":8080", nil)); return
    }
    mux := http.NewServeMux(); mux.HandleFunc("/sample", sample)
    go func() { log.Fatal(http.ListenAndServe(":8082", mux)) }()
    rt := nanofaas.NewRuntime(); rt.Register("calibration", handle)
    log.Fatal(rt.Start(context.Background()))
}
