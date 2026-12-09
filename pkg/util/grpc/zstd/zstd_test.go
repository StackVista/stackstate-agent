// Unless explicitly stated otherwise all files in this repository are licensed
// under the Apache License Version 2.0.
// This product includes software developed at Datadog (https://www.datadoghq.com/).
// Copyright 2026-present Datadog, Inc.

package zstd

import (
	"bytes"
	"errors"
	"io"
	"runtime"
	"testing"

	"github.com/klauspost/compress/zstd"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"google.golang.org/grpc/encoding"
)

// oversizedWindowFrame is a zstd frame header declaring a 512MiB window
// followed by an empty last raw block.
var oversizedWindowFrame = []byte{0x28, 0xb5, 0x2f, 0xfd, 0x00, 0x98, 0x01, 0x00, 0x00}

func TestRegisteredCompressorIsBounded(t *testing.T) {
	_, ok := encoding.GetCompressor(Name).(*compressor)
	assert.True(t, ok, "zstd compressor is %T", encoding.GetCompressor(Name))
}

func TestRoundTrip(t *testing.T) {
	c := encoding.GetCompressor(Name)
	payload := bytes.Repeat([]byte("stackstate-agent "), 64*1024)

	var buf bytes.Buffer
	w, err := c.Compress(&buf)
	require.NoError(t, err)
	_, err = w.Write(payload)
	require.NoError(t, err)
	require.NoError(t, w.Close())

	r, err := c.Decompress(&buf)
	require.NoError(t, err)
	got, err := io.ReadAll(r)
	require.NoError(t, err)
	assert.Equal(t, payload, got)
}

func TestOversizedWindowRejectedWithoutAllocation(t *testing.T) {
	c := encoding.GetCompressor(Name)

	var before, after runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)

	r, err := c.Decompress(bytes.NewReader(oversizedWindowFrame))
	if err == nil {
		_, err = io.ReadAll(r)
	}

	runtime.ReadMemStats(&after)
	assert.True(t, errors.Is(err, zstd.ErrWindowSizeExceeded), "got %v", err)
	assert.Less(t, after.TotalAlloc-before.TotalAlloc, uint64(64<<20))
}

func TestSetMaxRecvMsgSizeOnlyRaises(t *testing.T) {
	original := DecoderMaxWindow()
	t.Cleanup(func() { maxWindow.Store(original) })

	SetMaxRecvMsgSize(0)
	SetMaxRecvMsgSize(1 << 20)
	assert.Equal(t, uint64(defaultEncoderWindow), DecoderMaxWindow())

	SetMaxRecvMsgSize(32 << 20)
	assert.Equal(t, uint64(32<<20), DecoderMaxWindow())
	SetMaxRecvMsgSize(16 << 20)
	assert.Equal(t, uint64(32<<20), DecoderMaxWindow())

	SetMaxRecvMsgSize(1 << 40)
	assert.Equal(t, uint64(zstd.MaxWindowSize), DecoderMaxWindow())
}
