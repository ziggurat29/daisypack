# daisypack

This is an optional tool to create 'self-loading' executable images.  It was
motivated by the Daisy Seed 3, but ostensibly can be used with other ARM
firmware images.  The gist is that an image can be created with a self-loading
stub that copies sections to destinations, e.g. RAM, with optional compression.
Not every section needs to be processed this way, so some parts may remain in
place as XIP or constants, where other parts are decompressed to RAM for
faster execution or whatever is the motivation.

(The name is interim: the tool is meant to be board-agnostic, with the Daisy
Seed as its first target profile.)


## Status

Design only. See [docs/self-loading-image.md](docs/self-loading-image.md).

## Clone

## Build

## Flash and debug

## Layout

