// SPDX-License-Identifier: GPL-3.0-or-later
//
// Cap the Wayland output scale seen by GTK/Flutter. The S9 compositor
// advertises scale 4 (360 logical points -> 1440 physical pixels), which makes
// a desktop Flutter frame 1440x2960. Capping wl_output.scale at 2 makes GTK
// allocate 720x1344 buffers while keeping the same logical layout; ztMETRO
// upscales the surface to the panel. The app runner reads
// BIGOS_FLUTTER_BUFFER_SCALE from the device graphics quirks.
//
// The runner binary is built with ENABLE_EXPORTS, so this definition
// interposes libwayland-client's wl_proxy_add_listener for GTK's calls.

#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>

struct wl_proxy;
struct wl_output;

struct wl_interface {
  const char* name;
};

namespace {

using AddListenerFn = int (*)(wl_proxy*, void (**)(void), void*);
using GetInterfaceFn = const wl_interface* (*)(wl_proxy*);

int scale_cap() {
  const char* value = std::getenv("BIGOS_FLUTTER_BUFFER_SCALE");
  if (value == nullptr || value[0] == '\0') {
    return 0;
  }
  const int scale = std::atoi(value);
  return scale > 0 && scale < 16 ? scale : 0;
}

struct OutputListenerContext {
  void* original_data;
  void* original[8];
  void* wrapped[8];
};

using GeometryFn = void (*)(void*, wl_output*, int32_t, int32_t, int32_t,
                            int32_t, int32_t, const char*, const char*, int32_t);
using ModeFn = void (*)(void*, wl_output*, uint32_t, int32_t, int32_t, int32_t);
using DoneFn = void (*)(void*, wl_output*);
using ScaleFn = void (*)(void*, wl_output*, int32_t);
using StringFn = void (*)(void*, wl_output*, const char*);

void wrapped_geometry(void* data, wl_output* output, int32_t x, int32_t y,
                      int32_t physical_width, int32_t physical_height,
                      int32_t subpixel, const char* make, const char* model,
                      int32_t transform) {
  auto* ctx = static_cast<OutputListenerContext*>(data);
  auto fn = reinterpret_cast<GeometryFn>(ctx->original[0]);
  if (fn != nullptr) {
    fn(ctx->original_data, output, x, y, physical_width, physical_height,
       subpixel, make, model, transform);
  }
}

void wrapped_mode(void* data, wl_output* output, uint32_t flags, int32_t width,
                  int32_t height, int32_t refresh) {
  auto* ctx = static_cast<OutputListenerContext*>(data);
  auto fn = reinterpret_cast<ModeFn>(ctx->original[1]);
  if (fn != nullptr) {
    fn(ctx->original_data, output, flags, width, height, refresh);
  }
}

void wrapped_done(void* data, wl_output* output) {
  auto* ctx = static_cast<OutputListenerContext*>(data);
  auto fn = reinterpret_cast<DoneFn>(ctx->original[2]);
  if (fn != nullptr) {
    fn(ctx->original_data, output);
  }
}

void wrapped_scale(void* data, wl_output* output, int32_t factor) {
  auto* ctx = static_cast<OutputListenerContext*>(data);
  const int cap = scale_cap();
  if (cap > 0 && factor > cap) {
    factor = cap;
  }
  auto fn = reinterpret_cast<ScaleFn>(ctx->original[3]);
  if (fn != nullptr) {
    fn(ctx->original_data, output, factor);
  }
}

void wrapped_name(void* data, wl_output* output, const char* name) {
  auto* ctx = static_cast<OutputListenerContext*>(data);
  auto fn = reinterpret_cast<StringFn>(ctx->original[4]);
  if (fn != nullptr) {
    fn(ctx->original_data, output, name);
  }
}

void wrapped_description(void* data, wl_output* output, const char* description) {
  auto* ctx = static_cast<OutputListenerContext*>(data);
  auto fn = reinterpret_cast<StringFn>(ctx->original[5]);
  if (fn != nullptr) {
    fn(ctx->original_data, output, description);
  }
}

}  // namespace

extern "C" int wl_proxy_add_listener(wl_proxy* proxy,
                                     void (**implementation)(void), void* data) {
  static auto real_add_listener =
      reinterpret_cast<AddListenerFn>(dlsym(RTLD_NEXT, "wl_proxy_add_listener"));
  static auto get_interface =
      reinterpret_cast<GetInterfaceFn>(dlsym(RTLD_NEXT, "wl_proxy_get_interface"));
  if (real_add_listener == nullptr) {
    return -1;
  }
  const wl_interface* iface =
      get_interface != nullptr ? get_interface(proxy) : nullptr;
  const int cap = scale_cap();
  if (cap > 0 && implementation != nullptr && iface != nullptr &&
      iface->name != nullptr && std::strcmp(iface->name, "wl_output") == 0) {
    auto* ctx = static_cast<OutputListenerContext*>(
        std::calloc(1, sizeof(OutputListenerContext)));
    if (ctx != nullptr) {
      ctx->original_data = data;
      for (int i = 0; i < 6; ++i) {
        ctx->original[i] = reinterpret_cast<void*>(implementation[i]);
      }
      ctx->wrapped[0] = reinterpret_cast<void*>(wrapped_geometry);
      ctx->wrapped[1] = reinterpret_cast<void*>(wrapped_mode);
      ctx->wrapped[2] = reinterpret_cast<void*>(wrapped_done);
      ctx->wrapped[3] = reinterpret_cast<void*>(wrapped_scale);
      ctx->wrapped[4] = reinterpret_cast<void*>(wrapped_name);
      ctx->wrapped[5] = reinterpret_cast<void*>(wrapped_description);
      return real_add_listener(proxy,
                               reinterpret_cast<void (**)(void)>(ctx->wrapped),
                               ctx);
    }
  }
  return real_add_listener(proxy, implementation, data);
}
