// Unless explicitly stated otherwise all files in this repository are licensed
// under the Apache License Version 2.0.
// This product includes software developed at Datadog (https://www.datadoghq.com/).
// Copyright 2026-present Datadog, Inc.

//go:build otlp && test

package otlp

import (
	"bytes"
	"io"
	"testing"

	"github.com/klauspost/compress/zstd"
	"github.com/stretchr/testify/assert"
	"google.golang.org/grpc/encoding"
)

// With otlpreceiver (and so configgrpc's unbounded codec) linked, the
// process-wide gRPC zstd decoder must still refuse an oversized window.
func TestLinkedZstdCodecBoundsWindow(t *testing.T) {
	// zstd frame header declaring a 512MiB window, then an empty last block.
	frame := []byte{0x28, 0xb5, 0x2f, 0xfd, 0x00, 0x98, 0x01, 0x00, 0x00}

	r, err := encoding.GetCompressor("zstd").Decompress(bytes.NewReader(frame))
	if err == nil {
		_, err = io.ReadAll(r)
	}
	assert.ErrorIs(t, err, zstd.ErrWindowSizeExceeded)
}
