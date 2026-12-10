// Unless explicitly stated otherwise all files in this repository are licensed
// under the Apache License Version 2.0.
// This product includes software developed at Datadog (https://www.datadoghq.com/).
// Copyright 2026-present Datadog, Inc.

//go:build otlp && test

package otlp

import (
	"bytes"
	"compress/gzip"
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/klauspost/compress/zstd"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/component/componenttest"
	"go.opentelemetry.io/collector/confmap"
	"go.opentelemetry.io/collector/receiver"
	"go.opentelemetry.io/collector/receiver/otlpreceiver"

	"github.com/DataDog/datadog-agent/comp/core/hostname/hostnameimpl"
	serializermock "github.com/DataDog/datadog-agent/pkg/serializer/mocks"
)

func agentOTLPReceiverFactory(t *testing.T) receiver.Factory {
	t.Helper()
	factories, err := getComponents(serializermock.NewMetricSerializer(t), nil, nil, hostnameimpl.NewHostnameService(), nil)
	require.NoError(t, err)
	return factories.Receivers[component.MustNewType("otlp")]
}

func TestOTLPHTTPCompressionDefaults(t *testing.T) {
	factory := agentOTLPReceiverFactory(t)
	for _, tt := range []struct {
		name       string
		protocols  map[string]any
		http       bool
		grpc       bool
		algorithms []string
	}{
		{name: "no protocols"},
		{name: "grpc only", protocols: map[string]any{"grpc": nil}, grpc: true},
		{name: "null http", protocols: map[string]any{"http": nil}, http: true, algorithms: []string{"", "gzip"}},
		{name: "empty http", protocols: map[string]any{"http": map[string]any{}}, http: true, algorithms: []string{"", "gzip"}},
		{name: "disabled http", protocols: map[string]any{"grpc": nil, "http": map[string]any{"enabled": false}}, grpc: true},
		{
			name: "null allowlist", protocols: map[string]any{"http": map[string]any{"compression_algorithms": nil}},
			http: true, algorithms: []string{"", "gzip"},
		},
		{
			name: "both protocols", protocols: map[string]any{"grpc": nil, "http": map[string]any{"endpoint": "localhost:9999"}},
			http: true, grpc: true, algorithms: []string{"", "gzip"},
		},
		{
			name: "explicit allowlist", protocols: map[string]any{"http": map[string]any{"compression_algorithms": []string{""}}},
			http: true, algorithms: []string{""},
		},
	} {
		t.Run(tt.name, func(t *testing.T) {
			cfg := factory.CreateDefaultConfig().(*otlpreceiver.Config)
			require.NoError(t, confmap.NewFromStringMap(map[string]any{"protocols": tt.protocols}).Unmarshal(cfg))
			assert.Equal(t, tt.http, cfg.HTTP.HasValue())
			assert.Equal(t, tt.grpc, cfg.GRPC.HasValue())
			if tt.http {
				assert.Equal(t, tt.algorithms, cfg.HTTP.Get().ServerConfig.CompressionAlgorithms)
			}
		})
	}
}

// Exercise the shipped factory's HTTP configuration through the collector's
// real decompression middleware, including the empty Content-Encoding case.
func TestOTLPHTTPCompressionRequests(t *testing.T) {
	cfg := agentOTLPReceiverFactory(t).CreateDefaultConfig().(*otlpreceiver.Config)
	require.NoError(t, confmap.NewFromStringMap(map[string]any{
		"protocols": map[string]any{"http": nil},
	}).Unmarshal(cfg))

	payload := []byte(`{"resourceSpans":[]}`)
	received := make(chan []byte, 8)
	server, err := cfg.HTTP.Get().ServerConfig.ToServer(context.Background(), nil, componenttest.NewNopTelemetrySettings(), http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, readErr := io.ReadAll(r.Body)
		if readErr != nil {
			http.Error(w, readErr.Error(), http.StatusBadRequest)
			return
		}
		received <- body
		w.WriteHeader(http.StatusAccepted)
	}))
	require.NoError(t, err)
	ts := httptest.NewServer(server.Handler)
	defer ts.Close()

	var gz bytes.Buffer
	gw := gzip.NewWriter(&gz)
	_, err = gw.Write(payload)
	require.NoError(t, err)
	require.NoError(t, gw.Close())
	zw, err := zstd.NewWriter(nil)
	require.NoError(t, err)
	defer zw.Close()

	for _, tt := range []struct {
		name     string
		encoding string
		body     []byte
		status   int
	}{
		{name: "uncompressed", body: payload, status: http.StatusAccepted},
		{name: "gzip", encoding: "gzip", body: gz.Bytes(), status: http.StatusAccepted},
		{name: "zstd", encoding: "zstd", body: zw.EncodeAll(payload, nil), status: http.StatusBadRequest},
		// Empty zstd frame declaring a 64 MiB window.
		{name: "large zstd window", encoding: "zstd", body: []byte{0x28, 0xb5, 0x2f, 0xfd, 0x00, 0x80, 0x01, 0x00, 0x00}, status: http.StatusBadRequest},
	} {
		t.Run(tt.name, func(t *testing.T) {
			req, reqErr := http.NewRequest(http.MethodPost, ts.URL+"/v1/traces", bytes.NewReader(tt.body))
			require.NoError(t, reqErr)
			req.Header.Set("Content-Encoding", tt.encoding)
			resp, reqErr := ts.Client().Do(req)
			require.NoError(t, reqErr)
			defer resp.Body.Close()
			body, readErr := io.ReadAll(resp.Body)
			require.NoError(t, readErr)
			require.Equal(t, tt.status, resp.StatusCode, string(body))
			if tt.status == http.StatusAccepted {
				require.Len(t, received, 1)
				assert.Equal(t, payload, <-received)
			} else {
				assert.Contains(t, string(body), "unsupported Content-Encoding: zstd")
				assert.Empty(t, received, "rejected requests must not reach the OTLP handler")
			}
		})
	}
}
