# webgpu-testserver

A small WASIX HTTP server in C that checks that WebGPU works where it runs.

`GET /` creates a WebGPU instance, adapter and device, runs a compute shader on
4 values and on 2 MiB of data, reads the results back, and compares them with
the same computation on the CPU. The response is JSON:

- `ok`: whether both results match the CPU
- `adapter`: name, description, vendor and backend
- `small`, `large`: the two computations
- `instance`: a random ID per running instance, `request`: its request counter
- `ms`: time spent queued, in setup, in each computation, and in total

If anything fails, the status is 500, and `error` and `device_lost` say why.
Other paths return 404. Requests take turns on the GPU.

## Build

You need:

- [wasixcc](https://github.com/wasix-org/wasixcc) (tested with 0.4.2)
- a checkout of Wasmer's `webgpu` repository, for `webgpu.h` and the WASIX guest
  library `libwebgpu.a`. Use revision
  `0d83da3acc70dfe9d60871a0ca47537dd4ffc152`. **This repository is not public
  yet**, so for now only people with access to it can build the app.

```bash
./build.sh <path to the webgpu checkout>
```

This builds the guest library if necessary, and then `app.wasm`, which is not
committed.

## Run and deploy

The runtime has to provide WebGPU to its guests; without it the module does not
start, because its imports are missing. The server listens on `$PORT`, or on
port 80.

```bash
wasmer deploy --owner <owner>
```

`app.yaml` names no owner. Add `--registry <registry>` to deploy to another
registry than the active one.

## Check

```bash
./check.py https://<app domain>/
```

It sends one cold request and then 20 more, 4 at a time, prints status,
correctness and timings, and ends within a minute. The exit code is 0 only if
every result was correct. It needs only Python 3.
