// An HTTP server that computes with WebGPU on `GET /` and checks the result
// against the CPU. Every request makes its own instance, adapter and device.
#include <arpa/inet.h>
#include <errno.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#include <webgpu/webgpu.h>

#define SV(text) ((WGPUStringView){ (text), WGPU_STRLEN })
#define WAIT_NS (45ull * 1000 * 1000 * 1000)
#define LARGE (2u << 20)  // bytes
#define WORKGROUP 64

typedef struct {
    WGPUInstance instance;
    WGPUAdapter adapter;
    WGPUDevice device;
    WGPUQueue queue;
    bool lost;
    WGPUMapAsyncStatus mapped;
    char error[512];  // the first one
    char adapter_json[768];
} Gpu;

static double now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1e3 + t.tv_nsec / 1e6;
}

static bool fail(Gpu* gpu, const char* format, ...) {
    if (!gpu->error[0]) {
        va_list args;
        va_start(args, format);
        vsnprintf(gpu->error, sizeof gpu->error, format, args);
        va_end(args);
    }
    return false;
}

static void json_string(char* out, size_t size, const char* text, size_t length) {
    size_t n = 0;
    if (length == WGPU_STRLEN) length = text ? strlen(text) : 0;
    for (size_t i = 0; i < length && n + 8 < size; i++) {
        unsigned char c = text[i];
        if (c == '"' || c == '\\') out[n++] = '\\', out[n++] = c;
        else if (c < 0x20) n += snprintf(out + n, size - n, "\\u%04x", c);
        else out[n++] = c;
    }
    out[n] = 0;
}

static bool wait_for(Gpu* gpu, WGPUFuture future, const char* what) {
    WGPUFutureWaitInfo info = { future, false };
    WGPUWaitStatus status = wgpuInstanceWaitAny(gpu->instance, 1, &info, WAIT_NS);
    if (status != WGPUWaitStatus_Success || !info.completed) return fail(gpu, "waiting for %s: status %d", what, (int)status);
    return true;
}

static void on_adapter(WGPURequestAdapterStatus status, WGPUAdapter adapter, WGPUStringView message, void* u1, void* u2) {
    (void)u2;
    Gpu* gpu = u1;
    if (status != WGPURequestAdapterStatus_Success)
        fail(gpu, "request adapter (%d): %.*s", (int)status, (int)message.length, message.data);
    gpu->adapter = adapter;
}

static void on_device(WGPURequestDeviceStatus status, WGPUDevice device, WGPUStringView message, void* u1, void* u2) {
    (void)u2;
    Gpu* gpu = u1;
    if (status != WGPURequestDeviceStatus_Success)
        fail(gpu, "request device (%d): %.*s", (int)status, (int)message.length, message.data);
    gpu->device = device;
}

static void on_lost(WGPUDevice const* device, WGPUDeviceLostReason reason, WGPUStringView message, void* u1, void* u2) {
    (void)device; (void)u2;
    Gpu* gpu = u1;
    if (reason == WGPUDeviceLostReason_Destroyed) return;
    gpu->lost = true;
    fail(gpu, "device lost (%d): %.*s", (int)reason, (int)message.length, message.data);
}

static void on_error(WGPUDevice const* device, WGPUErrorType type, WGPUStringView message, void* u1, void* u2) {
    (void)device; (void)u2;
    fail(u1, "WebGPU error (%d): %.*s", (int)type, (int)message.length, message.data);
}

static void on_map(WGPUMapAsyncStatus status, WGPUStringView message, void* u1, void* u2) {
    (void)u2;
    Gpu* gpu = u1;
    gpu->mapped = status;
    if (status != WGPUMapAsyncStatus_Success)
        fail(gpu, "map (%d): %.*s", (int)status, (int)message.length, message.data);
}

static const char* backend_name(WGPUBackendType type) {
    switch (type) {
        case WGPUBackendType_Vulkan: return "vulkan";
        case WGPUBackendType_Metal: return "metal";
        case WGPUBackendType_D3D12: return "d3d12";
        case WGPUBackendType_OpenGL: return "opengl";
        case WGPUBackendType_OpenGLES: return "opengles";
        default: return "other";
    }
}

static bool open_gpu(Gpu* gpu) {
    static const WGPUInstanceFeatureName kFeatures[] = { WGPUInstanceFeatureName_TimedWaitAny };
    WGPUInstanceDescriptor instance = WGPU_INSTANCE_DESCRIPTOR_INIT;
    instance.requiredFeatureCount = 1;
    instance.requiredFeatures = kFeatures;
    gpu->instance = wgpuCreateInstance(&instance);
    if (!gpu->instance) return fail(gpu, "wgpuCreateInstance failed");

    WGPURequestAdapterCallbackInfo adapter = WGPU_REQUEST_ADAPTER_CALLBACK_INFO_INIT;
    adapter.mode = WGPUCallbackMode_WaitAnyOnly;
    adapter.callback = on_adapter;
    adapter.userdata1 = gpu;
    if (!wait_for(gpu, wgpuInstanceRequestAdapter(gpu->instance, NULL, adapter), "the adapter")) return false;
    if (!gpu->adapter) return fail(gpu, "no adapter");

    WGPUAdapterInfo info = WGPU_ADAPTER_INFO_INIT;
    if (wgpuAdapterGetInfo(gpu->adapter, &info) == WGPUStatus_Success) {
        char device[200], description[200], vendor[100];
        json_string(device, sizeof device, info.device.data, info.device.length);
        json_string(description, sizeof description, info.description.data, info.description.length);
        json_string(vendor, sizeof vendor, info.vendor.data, info.vendor.length);
        snprintf(gpu->adapter_json, sizeof gpu->adapter_json,
                 "{\"name\":\"%s\",\"description\":\"%s\",\"vendor\":\"%s\",\"backend\":\"%s\"}", device, description,
                 vendor, backend_name(info.backendType));
        wgpuAdapterInfoFreeMembers(info);
    }

    WGPUDeviceDescriptor descriptor = WGPU_DEVICE_DESCRIPTOR_INIT;
    descriptor.deviceLostCallbackInfo.mode = WGPUCallbackMode_AllowProcessEvents;
    descriptor.deviceLostCallbackInfo.callback = on_lost;
    descriptor.deviceLostCallbackInfo.userdata1 = gpu;
    descriptor.uncapturedErrorCallbackInfo.callback = on_error;
    descriptor.uncapturedErrorCallbackInfo.userdata1 = gpu;
    WGPURequestDeviceCallbackInfo device = WGPU_REQUEST_DEVICE_CALLBACK_INFO_INIT;
    device.mode = WGPUCallbackMode_WaitAnyOnly;
    device.callback = on_device;
    device.userdata1 = gpu;
    if (!wait_for(gpu, wgpuAdapterRequestDevice(gpu->adapter, &descriptor, device), "the device")) return false;
    if (!gpu->device) return fail(gpu, "no device");
    gpu->queue = wgpuDeviceGetQueue(gpu->device);
    return true;
}

static void close_gpu(Gpu* gpu) {
    if (gpu->queue) wgpuQueueRelease(gpu->queue);
    if (gpu->device) {
        wgpuDeviceDestroy(gpu->device);
        wgpuInstanceProcessEvents(gpu->instance);  // the callbacks use `gpu`
        wgpuDeviceRelease(gpu->device);
    }
    if (gpu->adapter) wgpuAdapterRelease(gpu->adapter);
    if (gpu->instance) wgpuInstanceRelease(gpu->instance);
}

static uint32_t on_cpu(uint32_t value) { return value * 1664525u + (value >> 7); }

static const char* kShader =
    "@group(0) @binding(0) var<storage, read_write> data: array<u32>;\n"
    "@compute @workgroup_size(64)\n"
    "fn main(@builtin(global_invocation_id) id: vec3<u32>) {\n"
    "    if (id.x < arrayLength(&data)) { data[id.x] = data[id.x] * 1664525u + (data[id.x] >> 7u); }\n"
    "}\n";

// Runs the shader on `count` values, and compares with the CPU. `first` gets the
// first values as the GPU returned them.
static bool compute(Gpu* gpu, const uint32_t* input, uint32_t count, uint32_t first[4], uint32_t* wrong) {
    uint64_t size = (uint64_t)count * 4;
    bool ok = false;
    WGPUBufferDescriptor descriptor = WGPU_BUFFER_DESCRIPTOR_INIT;
    descriptor.usage = WGPUBufferUsage_Storage | WGPUBufferUsage_CopySrc | WGPUBufferUsage_CopyDst;
    descriptor.size = size;
    WGPUBuffer storage = wgpuDeviceCreateBuffer(gpu->device, &descriptor);
    descriptor.usage = WGPUBufferUsage_MapRead | WGPUBufferUsage_CopyDst;
    WGPUBuffer readback = wgpuDeviceCreateBuffer(gpu->device, &descriptor);

    WGPUShaderSourceWGSL source = WGPU_SHADER_SOURCE_WGSL_INIT;
    source.code = SV(kShader);
    WGPUShaderModuleDescriptor module_descriptor = WGPU_SHADER_MODULE_DESCRIPTOR_INIT;
    module_descriptor.nextInChain = &source.chain;
    WGPUShaderModule module = wgpuDeviceCreateShaderModule(gpu->device, &module_descriptor);
    WGPUComputePipelineDescriptor pipeline_descriptor = WGPU_COMPUTE_PIPELINE_DESCRIPTOR_INIT;
    pipeline_descriptor.compute.module = module;
    WGPUComputePipeline pipeline = module ? wgpuDeviceCreateComputePipeline(gpu->device, &pipeline_descriptor) : NULL;
    WGPUBindGroupLayout layout = pipeline ? wgpuComputePipelineGetBindGroupLayout(pipeline, 0) : NULL;
    if (!storage || !readback || !layout) {
        fail(gpu, "could not create buffers or the pipeline");
        goto done;
    }
    wgpuQueueWriteBuffer(gpu->queue, storage, 0, input, size);
    {
        WGPUBindGroupEntry entry = WGPU_BIND_GROUP_ENTRY_INIT;
        entry.buffer = storage;
        WGPUBindGroupDescriptor group_descriptor = WGPU_BIND_GROUP_DESCRIPTOR_INIT;
        group_descriptor.layout = layout;
        group_descriptor.entryCount = 1;
        group_descriptor.entries = &entry;
        WGPUBindGroup group = wgpuDeviceCreateBindGroup(gpu->device, &group_descriptor);
        WGPUCommandEncoder encoder = wgpuDeviceCreateCommandEncoder(gpu->device, NULL);
        WGPUComputePassEncoder pass = encoder ? wgpuCommandEncoderBeginComputePass(encoder, NULL) : NULL;
        if (group && pass) {
            wgpuComputePassEncoderSetPipeline(pass, pipeline);
            wgpuComputePassEncoderSetBindGroup(pass, 0, group, 0, NULL);
            wgpuComputePassEncoderDispatchWorkgroups(pass, (count + WORKGROUP - 1) / WORKGROUP, 1, 1);
            wgpuComputePassEncoderEnd(pass);
            wgpuCommandEncoderCopyBufferToBuffer(encoder, storage, 0, readback, 0, size);
            WGPUCommandBuffer commands = wgpuCommandEncoderFinish(encoder, NULL);
            if (commands) {
                wgpuQueueSubmit(gpu->queue, 1, &commands);
                wgpuCommandBufferRelease(commands);
                ok = true;
            }
        }
        if (!ok) fail(gpu, "could not record commands");
        if (pass) wgpuComputePassEncoderRelease(pass);
        if (encoder) wgpuCommandEncoderRelease(encoder);
        if (group) wgpuBindGroupRelease(group);
    }
    if (!ok) goto done;
    ok = false;
    WGPUBufferMapCallbackInfo map = WGPU_BUFFER_MAP_CALLBACK_INFO_INIT;
    map.mode = WGPUCallbackMode_WaitAnyOnly;
    map.callback = on_map;
    map.userdata1 = gpu;
    if (!wait_for(gpu, wgpuBufferMapAsync(readback, WGPUMapMode_Read, 0, size, map), "the result")) goto done;
    wgpuInstanceProcessEvents(gpu->instance);  // for errors and a lost device
    if (gpu->error[0]) goto done;
    const uint32_t* output = wgpuBufferGetConstMappedRange(readback, 0, size);
    if (!output) {
        fail(gpu, "the mapped range is null");
        goto done;
    }
    memcpy(first, output, 16);
    *wrong = 0;
    for (uint32_t i = 0; i < count; i++) *wrong += output[i] != on_cpu(input[i]);
    wgpuBufferUnmap(readback);
    ok = true;
done:
    if (layout) wgpuBindGroupLayoutRelease(layout);
    if (pipeline) wgpuComputePipelineRelease(pipeline);
    if (module) wgpuShaderModuleRelease(module);
    if (readback) wgpuBufferRelease(readback);
    if (storage) wgpuBufferRelease(storage);
    return ok;
}

// Hosts may limit the devices of a guest, so requests take turns.
static pthread_mutex_t gpu_lock = PTHREAD_MUTEX_INITIALIZER;
static char instance_id[17];
static unsigned served;

// Returns the HTTP status.
static int run(char* body, size_t size) {
    double queued = now_ms();
    pthread_mutex_lock(&gpu_lock);
    unsigned number = ++served;
    double start = now_ms(), ready = start, small_done = start, large_done = start;
    Gpu gpu = { 0 };
    uint32_t small_wrong = 0, large_wrong = 0, large_first[4] = { 0 }, small_first[4] = { 0 };
    const uint32_t small[4] = { 1, 2, 300, 4000 + number };
    const uint32_t count = LARGE / 4;
    uint32_t* large = malloc(LARGE);
    bool ok = large != NULL || fail(&gpu, "out of memory");
    if (ok) {
        uint32_t value = number;
        for (uint32_t i = 0; i < count; i++) large[i] = value = value * 1103515245u + 12345u;
        start = now_ms();
        ok = open_gpu(&gpu);
        ready = now_ms();
    }
    if (ok) {
        ok = compute(&gpu, small, 4, small_first, &small_wrong);
        small_done = now_ms();
    }
    if (ok) {
        ok = compute(&gpu, large, count, large_first, &large_wrong);
        large_done = now_ms();
    }
    bool lost = gpu.lost;
    close_gpu(&gpu);
    double end = now_ms();
    pthread_mutex_unlock(&gpu_lock);
    free(large);

    const char* adapter = gpu.adapter_json[0] ? gpu.adapter_json : "null";
    if (!ok) {
        char error[1200];
        json_string(error, sizeof error, gpu.error, WGPU_STRLEN);
        fprintf(stderr, "request %u failed: %s\n", number, gpu.error);
        snprintf(body, size,
                 "{\"ok\":false,\"error\":\"%s\",\"device_lost\":%s,\"adapter\":%s,\"instance\":\"%s\",\"request\":%u,"
                 "\"ms\":{\"queued\":%.1f,\"total\":%.1f}}\n",
                 error, lost ? "true" : "false", adapter, instance_id, number, start - queued, end - start);
        return 500;
    }
    bool correct = !small_wrong && !large_wrong;
    snprintf(body, size,
             "{\"ok\":%s,\"adapter\":%s,"
             "\"small\":{\"input\":[%u,%u,%u,%u],\"output\":[%u,%u,%u,%u],\"matches_cpu\":%s},"
             "\"large\":{\"bytes\":%u,\"wrong_values\":%u,\"matches_cpu\":%s},"
             "\"instance\":\"%s\",\"request\":%u,"
             "\"ms\":{\"queued\":%.1f,\"setup\":%.1f,\"small\":%.1f,\"large\":%.1f,\"total\":%.1f}}\n",
             correct ? "true" : "false", adapter, small[0], small[1], small[2], small[3], small_first[0], small_first[1],
             small_first[2], small_first[3], small_wrong ? "false" : "true", LARGE, large_wrong,
             large_wrong ? "false" : "true", instance_id, number, start - queued, ready - start, small_done - ready,
             large_done - small_done, end - start);
    printf("request %u: %s setup %.1f ms, compute %.1f ms\n", number, correct ? "correct," : "WRONG RESULT,",
           ready - start, large_done - ready);
    fflush(stdout);
    return correct ? 200 : 500;
}

static void* serve(void* argument) {
    int fd = (int)(intptr_t)argument;
    char request[8192];
    size_t length = 0;
    struct timeval timeout = { 10, 0 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout);
    while (length < sizeof request - 1) {
        ssize_t got = recv(fd, request + length, sizeof request - 1 - length, 0);
        if (got <= 0) goto done;
        length += got;
        request[length] = 0;
        if (strstr(request, "\r\n\r\n")) break;
    }
    {
        char body[4096], head[256];
        int status = 404;
        snprintf(body, sizeof body, "{\"ok\":false,\"error\":\"only GET / exists\"}\n");
        if (!strncmp(request, "GET / ", 6) || !strncmp(request, "GET /?", 6)) status = run(body, sizeof body);
        const char* reason = status == 200 ? "OK" : status == 404 ? "Not Found" : "Internal Server Error";
        int n = snprintf(head, sizeof head,
                         "HTTP/1.1 %d %s\r\nContent-Type: application/json\r\nContent-Length: %zu\r\n"
                         "Cache-Control: no-store\r\nConnection: close\r\n\r\n",
                         status, reason, strlen(body));
        if (send(fd, head, n, 0) == n) {
            for (size_t sent = 0; sent < strlen(body);) {
                ssize_t m = send(fd, body + sent, strlen(body) - sent, 0);
                if (m <= 0) break;
                sent += m;
            }
        }
        shutdown(fd, SHUT_WR);
    }
done:
    close(fd);
    return NULL;
}

int main(void) {
    uint64_t id;
    if (getentropy(&id, sizeof id)) id = (uint64_t)time(NULL);
    snprintf(instance_id, sizeof instance_id, "%016llx", (unsigned long long)id);
    const char* port = getenv("PORT");
    struct sockaddr_in address = { .sin_family = AF_INET, .sin_port = htons(port ? atoi(port) : 80) };
    int listener = socket(AF_INET, SOCK_STREAM, 0), one = 1;
    setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    if (bind(listener, (struct sockaddr*)&address, sizeof address) || listen(listener, 64)) {
        perror("listen");
        return 1;
    }
    printf("instance %s listens on port %d\n", instance_id, ntohs(address.sin_port));
    fflush(stdout);
    for (;;) {
        int fd = accept(listener, NULL, NULL);
        if (fd < 0) {
            if (errno == EINTR || errno == ECONNABORTED) continue;
            perror("accept");
            return 1;
        }
        pthread_t thread;
        if (pthread_create(&thread, NULL, serve, (void*)(intptr_t)fd)) close(fd);
        else pthread_detach(thread);
    }
}
