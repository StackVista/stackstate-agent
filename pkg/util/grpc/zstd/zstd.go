// Copyright The OpenTelemetry Authors
// Copyright 2020 Mostyn Bramley-Moore.
// SPDX-License-Identifier: Apache-2.0

// Package zstd registers a gRPC zstd compressor whose decoder bounds the
// window a frame can make it allocate. It is adapted from
// go.opentelemetry.io/collector/config/configgrpc v1.71.0
// internal/grpccompression/zstd (GHSA-vf52-ppm4-c35w); remove it once the
// agent's configgrpc includes that fix.
package zstd

import (
	"io"
	"runtime"
	"sync"
	"sync/atomic"

	"github.com/klauspost/compress/zstd"
	"google.golang.org/grpc/encoding"
)

// Name is the content-coding used for zstd-compressed gRPC payloads.
const Name = "zstd"

// defaultEncoderWindow is the largest window a default zstd encoder declares
// for payloads it does not buffer whole, so the bound never goes below it.
const defaultEncoderWindow = 8 << 20

var maxWindow atomic.Uint64

var encoderOptions = []zstd.EOption{
	zstd.WithWindowSize(512 * 1024),
}

var decoderOptions = []zstd.DOption{
	zstd.WithDecoderConcurrency(1),
}

func init() {
	maxWindow.Store(defaultEncoderWindow)
	// Overwrite any registered zstd codec: configgrpc v0.150 registers an
	// unbounded one in a non-clobbering init, so this wins in either order.
	encoding.RegisterCompressor(&compressor{})
}

// SetMaxRecvMsgSize raises the window bound to the largest message size any
// gRPC server in the process accepts; it never lowers the bound.
func SetMaxRecvMsgSize(size int) {
	if size <= 0 {
		return
	}
	window := min(uint64(size), uint64(zstd.MaxWindowSize))
	for {
		current := maxWindow.Load()
		if window <= current || maxWindow.CompareAndSwap(current, window) {
			return
		}
	}
}

// DecoderMaxWindow returns the largest window the decoder will allocate.
func DecoderMaxWindow() uint64 {
	return maxWindow.Load()
}

type compressor struct {
	encoderPool sync.Pool
	decoderPool sync.Pool
}

func (c *compressor) Compress(w io.Writer) (io.WriteCloser, error) {
	enc, ok := c.encoderPool.Get().(*zstd.Encoder)
	if !ok {
		var err error
		enc, err = zstd.NewWriter(w, encoderOptions...)
		if err != nil {
			return nil, err
		}
	} else {
		enc.Reset(w)
	}

	wrapper := &encoderWrapper{Encoder: enc, pool: &c.encoderPool}
	runtime.SetFinalizer(wrapper, (*encoderWrapper).finalize)
	return wrapper, nil
}

func (c *compressor) Decompress(r io.Reader) (io.Reader, error) {
	window := maxWindow.Load()

	dec := c.takeDecoder(window)
	if dec == nil {
		opts := make([]zstd.DOption, 0, len(decoderOptions)+1)
		opts = append(opts, decoderOptions...)
		opts = append(opts, zstd.WithDecoderMaxWindow(window))

		var err error
		dec, err = zstd.NewReader(r, opts...)
		if err != nil {
			return nil, err
		}
	} else if err := dec.Reset(r); err != nil {
		c.decoderPool.Put(&pooledDecoder{decoder: dec, window: window})
		return nil, err
	}

	wrapper := &decoderWrapper{Decoder: dec, pool: &c.decoderPool, window: window}
	runtime.SetFinalizer(wrapper, (*decoderWrapper).finalize)
	return wrapper, nil
}

func (c *compressor) Name() string {
	return Name
}

// takeDecoder drops a pooled decoder created under a different bound, so
// raising the bound never leaves a decoder that rejects an acceptable frame.
func (c *compressor) takeDecoder(window uint64) *zstd.Decoder {
	pd, ok := c.decoderPool.Get().(*pooledDecoder)
	if !ok {
		return nil
	}
	if pd.window != window {
		pd.decoder.Close()
		return nil
	}
	return pd.decoder
}

type pooledDecoder struct {
	decoder *zstd.Decoder
	window  uint64
}

type encoderWrapper struct {
	*zstd.Encoder
	pool *sync.Pool
	once sync.Once
}

func (w *encoderWrapper) Close() error {
	err := w.Encoder.Close()
	w.once.Do(func() { w.pool.Put(w.Encoder) })
	return err
}

func (w *encoderWrapper) finalize() {
	w.once.Do(func() {
		w.Encoder.Reset(nil)
		w.pool.Put(w.Encoder)
	})
}

type decoderWrapper struct {
	*zstd.Decoder
	pool     *sync.Pool
	window   uint64
	once     sync.Once
	released atomic.Bool
}

func (d *decoderWrapper) Read(p []byte) (int, error) {
	// A released decoder may already belong to another message.
	if d.released.Load() {
		return 0, zstd.ErrDecoderClosed
	}
	n, err := d.Decoder.Read(p)
	if err != nil {
		d.release()
	}
	return n, err
}

// Close returns the decoder to the pool; grpc-go calls it when done with a
// message, including when it stops early at the receive size limit.
func (d *decoderWrapper) Close() error {
	d.release()
	return nil
}

func (d *decoderWrapper) finalize() {
	d.release()
}

func (d *decoderWrapper) release() {
	d.once.Do(func() {
		d.released.Store(true)
		if err := d.Decoder.Reset(nil); err == nil {
			d.pool.Put(&pooledDecoder{decoder: d.Decoder, window: d.window})
		}
	})
}
