// ets2auto.dll — SCS SDK plugin for Euro Truck Simulator 2 (SDK 1.16, telemetry 1.01, input 1.00).
//
// * Telemetry: publishes truck/trailer/job state, configuration dumps and gameplay events into the
//   shared memory block ETS2AUTO_TELEM_NAME (seqlock, copied at every frame_end).
// * Input: registers a *semantical* input device covering every semantical mix of the game's
//   controls.sii (driving axes, buttons, UI navigation). The bot writes desired states into
//   ETS2AUTO_CTRL_NAME; the plugin turns state changes into input events each render frame and
//   releases everything when the bot's heartbeat goes stale.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>

#include "scssdk_input.h"
#include "scssdk_telemetry.h"
#include "eurotrucks2/scssdk_eut2.h"
#include "eurotrucks2/scssdk_input_eut2.h"
#include "eurotrucks2/scssdk_telemetry_eut2.h"
#include "common/scssdk_telemetry_common_channels.h"
#include "common/scssdk_telemetry_common_configs.h"
#include "common/scssdk_telemetry_common_gameplay_events.h"
#include "common/scssdk_telemetry_job_common_channels.h"
#include "common/scssdk_telemetry_trailer_common_channels.h"
#include "common/scssdk_telemetry_truck_common_channels.h"

#include "ets2auto_shared.h"
#include "inputs.inc"

static const unsigned AXIS_COUNT = sizeof(AXIS_NAMES) / sizeof(AXIS_NAMES[0]);
static const unsigned BUTTON_COUNT = sizeof(BUTTON_NAMES) / sizeof(BUTTON_NAMES[0]);
static_assert(AXIS_COUNT <= E2A_MAX_AXES, "too many axes");
static_assert(BUTTON_COUNT <= E2A_MAX_BUTTONS, "too many buttons");
static_assert(AXIS_COUNT + BUTTON_COUNT <= SCS_INPUT_MAX_INPUT_COUNT, "too many inputs");

// ---------------------------------------------------------------- shared memory
static HANDLE g_telem_map = nullptr, g_ctrl_map = nullptr;
static e2a_telemetry_t *g_telem = nullptr;  // shared
static e2a_control_t *g_ctrl = nullptr;     // shared
static e2a_telemetry_t g_stage;             // private staging copy, published at frame_end
static scs_log_t g_log = nullptr;
static bool g_telemetry_up = false, g_input_up = false;

static void log_msg(scs_log_type_t type, const char *fmt, ...) {
    if (!g_log) return;
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    char line[540];
    snprintf(line, sizeof line, "[ets2auto] %s", buf);
    g_log(type, line);
}

template <typename T>
static T *open_map(const wchar_t *name, HANDLE &h) {
    if (h) return reinterpret_cast<T *>(MapViewOfFile(h, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(T)));
    h = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0, sizeof(T), name);
    if (!h) return nullptr;
    return reinterpret_cast<T *>(MapViewOfFile(h, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(T)));
}

static bool ensure_shared() {
    if (!g_telem) {
        bool existed = false;
        g_telem = open_map<e2a_telemetry_t>(ETS2AUTO_TELEM_NAME, g_telem_map);
        (void)existed;
        if (!g_telem) return false;
    }
    if (!g_ctrl) {
        g_ctrl = open_map<e2a_control_t>(ETS2AUTO_CTRL_NAME, g_ctrl_map);
        if (!g_ctrl) return false;
        g_ctrl->version = ETS2AUTO_PROTO_VERSION;
        g_ctrl->axis_count = AXIS_COUNT;
        g_ctrl->button_count = BUTTON_COUNT;
        for (unsigned i = 0; i < AXIS_COUNT; ++i) strncpy_s(g_ctrl->axis_names[i], AXIS_NAMES[i], _TRUNCATE);
        for (unsigned i = 0; i < BUTTON_COUNT; ++i) strncpy_s(g_ctrl->button_names[i], BUTTON_NAMES[i], _TRUNCATE);
    }
    return true;
}

static void publish() {
    if (!g_telem) return;
    g_stage.version = ETS2AUTO_PROTO_VERSION;
    g_stage.write_tick_ms = GetTickCount64();
    uint32_t seq = g_telem->seq;
    InterlockedExchange(reinterpret_cast<volatile LONG *>(&g_telem->seq), static_cast<LONG>(seq | 1u));
    MemoryBarrier();
    const size_t off = offsetof(e2a_telemetry_t, frame);
    memcpy(reinterpret_cast<char *>(g_telem) + off, reinterpret_cast<const char *>(&g_stage) + off, sizeof(e2a_telemetry_t) - off);
    g_telem->version = ETS2AUTO_PROTO_VERSION;
    MemoryBarrier();
    InterlockedExchange(reinterpret_cast<volatile LONG *>(&g_telem->seq), static_cast<LONG>((seq | 1u) + 1u));
}

// ---------------------------------------------------------------- value helpers
static void copy_str(char *dst, size_t n, const char *src) { strncpy_s(dst, n, src ? src : "", _TRUNCATE); }

static void append_value(char *buf, size_t n, const scs_named_value_t *a) {
    char tmp[256];
    const scs_value_t &v = a->value;
    char key[96];
    if (a->index != SCS_U32_NIL) snprintf(key, sizeof key, "%s[%u]", a->name, a->index);
    else snprintf(key, sizeof key, "%s", a->name);
    switch (v.type) {
        case SCS_VALUE_TYPE_bool: snprintf(tmp, sizeof tmp, "%s=%u;", key, v.value_bool.value); break;
        case SCS_VALUE_TYPE_s32: snprintf(tmp, sizeof tmp, "%s=%d;", key, v.value_s32.value); break;
        case SCS_VALUE_TYPE_u32: snprintf(tmp, sizeof tmp, "%s=%u;", key, v.value_u32.value); break;
        case SCS_VALUE_TYPE_u64: snprintf(tmp, sizeof tmp, "%s=%llu;", key, (unsigned long long)v.value_u64.value); break;
        case SCS_VALUE_TYPE_s64: snprintf(tmp, sizeof tmp, "%s=%lld;", key, (long long)v.value_s64.value); break;
        case SCS_VALUE_TYPE_float: snprintf(tmp, sizeof tmp, "%s=%g;", key, v.value_float.value); break;
        case SCS_VALUE_TYPE_double: snprintf(tmp, sizeof tmp, "%s=%.10g;", key, v.value_double.value); break;
        case SCS_VALUE_TYPE_fvector:
            snprintf(tmp, sizeof tmp, "%s=%g,%g,%g;", key, v.value_fvector.x, v.value_fvector.y, v.value_fvector.z);
            break;
        case SCS_VALUE_TYPE_dvector:
            snprintf(tmp, sizeof tmp, "%s=%.6f,%.6f,%.6f;", key, v.value_dvector.x, v.value_dvector.y, v.value_dvector.z);
            break;
        case SCS_VALUE_TYPE_euler:
            snprintf(tmp, sizeof tmp, "%s=%g,%g,%g;", key, v.value_euler.heading, v.value_euler.pitch, v.value_euler.roll);
            break;
        case SCS_VALUE_TYPE_fplacement:
            snprintf(tmp, sizeof tmp, "%s=%g,%g,%g,%g,%g,%g;", key, v.value_fplacement.position.x, v.value_fplacement.position.y,
                     v.value_fplacement.position.z, v.value_fplacement.orientation.heading, v.value_fplacement.orientation.pitch,
                     v.value_fplacement.orientation.roll);
            break;
        case SCS_VALUE_TYPE_dplacement:
            snprintf(tmp, sizeof tmp, "%s=%.4f,%.4f,%.4f,%g,%g,%g;", key, v.value_dplacement.position.x, v.value_dplacement.position.y,
                     v.value_dplacement.position.z, v.value_dplacement.orientation.heading, v.value_dplacement.orientation.pitch,
                     v.value_dplacement.orientation.roll);
            break;
        case SCS_VALUE_TYPE_string: snprintf(tmp, sizeof tmp, "%s=%s;", key, v.value_string.value ? v.value_string.value : ""); break;
        default: snprintf(tmp, sizeof tmp, "%s=?;", key); break;
    }
    strncat_s(buf, n, tmp, _TRUNCATE);
}

static float as_float(const scs_value_t &v) {
    switch (v.type) {
        case SCS_VALUE_TYPE_float: return v.value_float.value;
        case SCS_VALUE_TYPE_double: return static_cast<float>(v.value_double.value);
        case SCS_VALUE_TYPE_s32: return static_cast<float>(v.value_s32.value);
        case SCS_VALUE_TYPE_u32: return static_cast<float>(v.value_u32.value);
        case SCS_VALUE_TYPE_u64: return static_cast<float>(v.value_u64.value);
        case SCS_VALUE_TYPE_bool: return v.value_bool.value ? 1.f : 0.f;
        default: return 0.f;
    }
}

static uint64_t as_u64(const scs_value_t &v) {
    switch (v.type) {
        case SCS_VALUE_TYPE_u64: return v.value_u64.value;
        case SCS_VALUE_TYPE_u32: return v.value_u32.value;
        case SCS_VALUE_TYPE_s32: return static_cast<uint64_t>(v.value_s32.value);
        case SCS_VALUE_TYPE_s64: return static_cast<uint64_t>(v.value_s64.value);
        default: return static_cast<uint64_t>(as_float(v));
    }
}

static void as_vec(const scs_value_t &v, float out[3]) {
    if (v.type == SCS_VALUE_TYPE_fvector) {
        out[0] = v.value_fvector.x; out[1] = v.value_fvector.y; out[2] = v.value_fvector.z;
    } else if (v.type == SCS_VALUE_TYPE_dvector) {
        out[0] = (float)v.value_dvector.x; out[1] = (float)v.value_dvector.y; out[2] = (float)v.value_dvector.z;
    }
}

// ---------------------------------------------------------------- channel callbacks
// Each channel writes into a field of g_stage; `context` points at the destination.
#define CB(name) static SCSAPI_VOID name(const scs_string_t, const scs_u32_t index, const scs_value_t *const value, const scs_context_t ctx)
CB(cb_float) { (void)index; *static_cast<float *>(ctx) = value ? as_float(*value) : 0.f; }
CB(cb_s32) { (void)index; *static_cast<int32_t *>(ctx) = value ? (value->type == SCS_VALUE_TYPE_s32 ? value->value_s32.value : (int32_t)as_float(*value)) : 0; }
CB(cb_u32) { (void)index; *static_cast<uint32_t *>(ctx) = value ? (uint32_t)as_u64(*value) : 0; }
CB(cb_bool) { (void)index; *static_cast<uint8_t *>(ctx) = (value && value->type == SCS_VALUE_TYPE_bool) ? value->value_bool.value : 0; }
CB(cb_fvec) {
    (void)index;
    float *f = static_cast<float *>(ctx);
    if (value) as_vec(*value, f); else f[0] = f[1] = f[2] = 0.f;
}
CB(cb_dplacement) {
    (void)index;
    e2a_placement_t *p = static_cast<e2a_placement_t *>(ctx);
    if (!value || value->type != SCS_VALUE_TYPE_dplacement) return;
    p->x = value->value_dplacement.position.x;
    p->y = value->value_dplacement.position.y;
    p->z = value->value_dplacement.position.z;
    p->heading = value->value_dplacement.orientation.heading;
    p->pitch = value->value_dplacement.orientation.pitch;
    p->roll = value->value_dplacement.orientation.roll;
}
CB(cb_wheel_float) {
    float *arr = static_cast<float *>(ctx);
    if (index < E2A_MAX_WHEELS) arr[index] = value ? as_float(*value) : 0.f;
}
CB(cb_wheel_bool) {
    uint8_t *arr = static_cast<uint8_t *>(ctx);
    if (index < E2A_MAX_WHEELS) arr[index] = (value && value->type == SCS_VALUE_TYPE_bool) ? value->value_bool.value : 0;
}
#undef CB

// ---------------------------------------------------------------- telemetry events
static SCSAPI_VOID on_frame_start(const scs_event_t, const void *const event_info, const scs_context_t) {
    const scs_telemetry_frame_start_t *info = static_cast<const scs_telemetry_frame_start_t *>(event_info);
    g_stage.render_time_us = info->render_time;
    g_stage.simulation_time_us = info->simulation_time;
    g_stage.paused_simulation_time_us = info->paused_simulation_time;
}

static SCSAPI_VOID on_frame_end(const scs_event_t, const void *const, const scs_context_t) {
    g_stage.frame++;
    publish();
}

static SCSAPI_VOID on_pause(const scs_event_t event, const void *const, const scs_context_t) {
    g_stage.paused = (event == SCS_TELEMETRY_EVENT_paused) ? 1 : 0;
    publish();
}

static int trailer_index_from_id(const char *id) {
    if (strcmp(id, "trailer") == 0) return 0;
    if (strncmp(id, "trailer.", 8) == 0) return atoi(id + 8);
    return -1;
}

static void store_config_dump(const char *id, const scs_named_value_t *attrs) {
    int slot = -1;
    for (uint32_t i = 0; i < g_stage.config_count; ++i)
        if (strcmp(g_stage.configs[i].id, id) == 0) { slot = (int)i; break; }
    if (slot < 0) {
        if (g_stage.config_count >= E2A_MAX_CONFIGS) slot = E2A_MAX_CONFIGS - 1;
        else slot = (int)g_stage.config_count++;
        copy_str(g_stage.configs[slot].id, sizeof g_stage.configs[slot].id, id);
    }
    e2a_config_dump_t &d = g_stage.configs[slot];
    d.data[0] = 0;
    for (const scs_named_value_t *a = attrs; a && a->name; ++a) append_value(d.data, sizeof d.data, a);
    d.seq++;
}

static SCSAPI_VOID on_configuration(const scs_event_t, const void *const event_info, const scs_context_t) {
    const scs_telemetry_configuration_t *cfg = static_cast<const scs_telemetry_configuration_t *>(event_info);
    const char *id = cfg->id;
    store_config_dump(id, cfg->attributes);

    if (strcmp(id, SCS_TELEMETRY_CONFIG_truck) == 0) {
        bool any = false;
        g_stage.wheel_count = 0;
        for (const scs_named_value_t *a = cfg->attributes; a && a->name; ++a) {
            any = true;
            const char *n = a->name;
            const scs_value_t &v = a->value;
            unsigned i = a->index;
            if (!strcmp(n, "brand_id")) copy_str(g_stage.truck_brand_id, E2A_STR, v.value_string.value);
            else if (!strcmp(n, "brand")) copy_str(g_stage.truck_brand, E2A_STR, v.value_string.value);
            else if (!strcmp(n, "id")) copy_str(g_stage.truck_id, E2A_STR, v.value_string.value);
            else if (!strcmp(n, "name")) copy_str(g_stage.truck_name, E2A_STR, v.value_string.value);
            else if (!strcmp(n, "fuel.capacity")) g_stage.fuel_capacity = as_float(v);
            else if (!strcmp(n, "rpm.limit")) g_stage.rpm_limit = as_float(v);
            else if (!strcmp(n, "gears.forward")) g_stage.gears_forward = (uint32_t)as_u64(v);
            else if (!strcmp(n, "gears.reverse")) g_stage.gears_reverse = (uint32_t)as_u64(v);
            else if (!strcmp(n, "retarder.steps")) g_stage.retarder_steps = (uint32_t)as_u64(v);
            else if (!strcmp(n, "cabin.position")) as_vec(v, g_stage.cabin_position);
            else if (!strcmp(n, "head.position")) as_vec(v, g_stage.head_position);
            else if (!strcmp(n, "hook.position")) as_vec(v, g_stage.hook_position);
            else if (!strcmp(n, "wheels.count")) g_stage.wheel_count = (uint32_t)as_u64(v);
            else if (!strcmp(n, "wheel.position") && i < E2A_MAX_WHEELS) as_vec(v, g_stage.wheel_pos[i]);
            else if (!strcmp(n, "wheel.radius") && i < E2A_MAX_WHEELS) g_stage.wheel_radius[i] = as_float(v);
            else if (!strcmp(n, "wheel.steerable") && i < E2A_MAX_WHEELS) g_stage.wheel_steerable[i] = v.value_bool.value;
        }
        g_stage.truck_cfg_valid = any ? 1 : 0;
    } else if (trailer_index_from_id(id) >= 0) {
        int ti = trailer_index_from_id(id);
        if (ti >= E2A_MAX_TRAILERS) return;
        e2a_trailer_t &t = g_stage.trailer[ti];
        bool any = false;
        t.wheel_count = 0;
        for (const scs_named_value_t *a = cfg->attributes; a && a->name; ++a) {
            any = true;
            const char *n = a->name;
            const scs_value_t &v = a->value;
            unsigned i = a->index;
            if (!strcmp(n, "id")) copy_str(t.id, E2A_STR, v.value_string.value);
            else if (!strcmp(n, "cargo.accessory.id")) copy_str(t.cargo_accessory_id, E2A_STR, v.value_string.value);
            else if (!strcmp(n, "body.type")) copy_str(t.body_type, E2A_STR, v.value_string.value);
            else if (!strcmp(n, "license.plate")) copy_str(t.license_plate, E2A_STR, v.value_string.value);
            else if (!strcmp(n, "hook.position")) as_vec(v, t.hook_position);
            else if (!strcmp(n, "wheels.count")) t.wheel_count = (uint32_t)as_u64(v);
            else if (!strcmp(n, "wheel.position") && i < E2A_MAX_WHEELS) as_vec(v, t.wheel_pos[i]);
        }
        t.cfg_valid = any ? 1 : 0;
    } else if (strcmp(id, SCS_TELEMETRY_CONFIG_job) == 0) {
        bool any = false;
        for (const scs_named_value_t *a = cfg->attributes; a && a->name; ++a) {
            any = true;
            const char *n = a->name;
            const scs_value_t &v = a->value;
            const char *s = (v.type == SCS_VALUE_TYPE_string) ? v.value_string.value : nullptr;
            if (!strcmp(n, "cargo.id")) copy_str(g_stage.job_cargo_id, E2A_STR, s);
            else if (!strcmp(n, "cargo")) copy_str(g_stage.job_cargo, E2A_STR, s);
            else if (!strcmp(n, "cargo.mass")) g_stage.job_cargo_mass = as_float(v);
            else if (!strcmp(n, "destination.city.id")) copy_str(g_stage.job_dst_city_id, E2A_STR, s);
            else if (!strcmp(n, "destination.city")) copy_str(g_stage.job_dst_city, E2A_STR, s);
            else if (!strcmp(n, "destination.company.id")) copy_str(g_stage.job_dst_company_id, E2A_STR, s);
            else if (!strcmp(n, "destination.company")) copy_str(g_stage.job_dst_company, E2A_STR, s);
            else if (!strcmp(n, "source.city.id")) copy_str(g_stage.job_src_city_id, E2A_STR, s);
            else if (!strcmp(n, "source.city")) copy_str(g_stage.job_src_city, E2A_STR, s);
            else if (!strcmp(n, "source.company.id")) copy_str(g_stage.job_src_company_id, E2A_STR, s);
            else if (!strcmp(n, "source.company")) copy_str(g_stage.job_src_company, E2A_STR, s);
            else if (!strcmp(n, "income")) g_stage.job_income = as_u64(v);
            else if (!strcmp(n, "delivery.time")) g_stage.job_delivery_time = (uint32_t)as_u64(v);
            else if (!strcmp(n, "planned_distance.km")) g_stage.job_planned_distance_km = (uint32_t)as_u64(v);
            else if (!strcmp(n, "cargo.loaded")) g_stage.job_cargo_loaded = v.value_bool.value;
            else if (!strcmp(n, "job.market")) copy_str(g_stage.job_market, E2A_STR, s);
            else if (!strcmp(n, "is.special.job")) g_stage.job_special = v.value_bool.value;
        }
        g_stage.job_active = any ? 1 : 0;
        if (!any) {
            g_stage.job_cargo_id[0] = g_stage.job_dst_city_id[0] = g_stage.job_dst_company_id[0] = 0;
            g_stage.job_src_city_id[0] = g_stage.job_src_company_id[0] = 0;
            g_stage.job_income = 0;
        }
    }
    publish();
}

static SCSAPI_VOID on_gameplay(const scs_event_t, const void *const event_info, const scs_context_t) {
    const scs_telemetry_gameplay_event_t *ev = static_cast<const scs_telemetry_gameplay_event_t *>(event_info);
    e2a_event_t &e = g_stage.events[g_stage.event_seq % E2A_MAX_EVENTS];
    e.seq = g_stage.event_seq;
    e.game_time = g_stage.game_time;
    copy_str(e.id, sizeof e.id, ev->id);
    e.data[0] = 0;
    for (const scs_named_value_t *a = ev->attributes; a && a->name; ++a) append_value(e.data, sizeof e.data, a);
    g_stage.event_seq++;
    log_msg(SCS_LOG_TYPE_message, "gameplay event %s %s", e.id, e.data);
    publish();
}

// ---------------------------------------------------------------- telemetry init
struct ChannelReg {
    const char *name;
    scs_u32_t index;
    scs_value_type_t type;
    scs_u32_t flags;
    scs_telemetry_channel_callback_t cb;
    void *ctx;
};

SCSAPI_RESULT scs_telemetry_init(const scs_u32_t version, const scs_telemetry_init_params_t *const params) {
    if (version != SCS_TELEMETRY_VERSION_1_01) return SCS_RESULT_unsupported;
    const scs_telemetry_init_params_v101_t *p = static_cast<const scs_telemetry_init_params_v101_t *>(params);
    g_log = p->common.log;
    if (!ensure_shared()) {
        log_msg(SCS_LOG_TYPE_error, "cannot create shared memory (%lu)", GetLastError());
        return SCS_RESULT_generic_error;
    }
    memset(&g_stage, 0, sizeof g_stage);
    g_stage.version = ETS2AUTO_PROTO_VERSION;
    copy_str(g_stage.game_id, sizeof g_stage.game_id, p->common.game_id);
    copy_str(g_stage.game_name, sizeof g_stage.game_name, p->common.game_name);
    g_stage.game_version = p->common.game_version;
    g_stage.telemetry_version = version;
    g_stage.sdk_active = 1;
    g_stage.paused = 1;
    g_stage.input_registered = g_input_up ? 1 : 0;

    bool ok = p->register_for_event(SCS_TELEMETRY_EVENT_frame_start, on_frame_start, nullptr) == SCS_RESULT_ok;
    ok &= p->register_for_event(SCS_TELEMETRY_EVENT_frame_end, on_frame_end, nullptr) == SCS_RESULT_ok;
    ok &= p->register_for_event(SCS_TELEMETRY_EVENT_paused, on_pause, nullptr) == SCS_RESULT_ok;
    ok &= p->register_for_event(SCS_TELEMETRY_EVENT_started, on_pause, nullptr) == SCS_RESULT_ok;
    ok &= p->register_for_event(SCS_TELEMETRY_EVENT_configuration, on_configuration, nullptr) == SCS_RESULT_ok;
    p->register_for_event(SCS_TELEMETRY_EVENT_gameplay, on_gameplay, nullptr);
    if (!ok) {
        log_msg(SCS_LOG_TYPE_error, "event registration failed");
        return SCS_RESULT_generic_error;
    }

    e2a_telemetry_t &s = g_stage;
    const scs_u32_t NIL = SCS_U32_NIL, F0 = SCS_TELEMETRY_CHANNEL_FLAG_none;
    std::vector<ChannelReg> regs = {
        {"game.time", NIL, SCS_VALUE_TYPE_u32, F0, cb_u32, &s.game_time},
        {"local.scale", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.local_scale},
        {"rest.stop", NIL, SCS_VALUE_TYPE_s32, F0, cb_s32, &s.rest_stop},
        {"mandatory.break", NIL, SCS_VALUE_TYPE_s32, F0, cb_s32, &s.mandatory_break},
        {"truck.world.placement", NIL, SCS_VALUE_TYPE_dplacement, F0, cb_dplacement, &s.placement},
        {"truck.local.velocity.linear", NIL, SCS_VALUE_TYPE_fvector, F0, cb_fvec, s.local_velocity},
        {"truck.local.velocity.angular", NIL, SCS_VALUE_TYPE_fvector, F0, cb_fvec, s.local_angular_velocity},
        {"truck.local.acceleration.linear", NIL, SCS_VALUE_TYPE_fvector, F0, cb_fvec, s.local_acceleration},
        {"truck.speed", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.speed},
        {"truck.engine.rpm", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.engine_rpm},
        {"truck.engine.gear", NIL, SCS_VALUE_TYPE_s32, F0, cb_s32, &s.gear},
        {"truck.displayed.gear", NIL, SCS_VALUE_TYPE_s32, F0, cb_s32, &s.displayed_gear},
        {"truck.input.steering", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.input_steering},
        {"truck.input.throttle", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.input_throttle},
        {"truck.input.brake", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.input_brake},
        {"truck.input.clutch", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.input_clutch},
        {"truck.effective.steering", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.effective_steering},
        {"truck.effective.throttle", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.effective_throttle},
        {"truck.effective.brake", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.effective_brake},
        {"truck.effective.clutch", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.effective_clutch},
        {"truck.cruise_control", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.cruise_control},
        {"truck.fuel.amount", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.fuel},
        {"truck.fuel.consumption.average", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.fuel_avg_consumption},
        {"truck.fuel.range", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.fuel_range},
        {"truck.fuel.warning", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.fuel_warning},
        {"truck.adblue", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.adblue},
        {"truck.brake.air.pressure", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.air_pressure},
        {"truck.brake.air.pressure.warning", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.air_pressure_warning},
        {"truck.brake.air.pressure.emergency", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.air_pressure_emergency},
        {"truck.brake.temperature", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.brake_temperature},
        {"truck.brake.parking", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.parking_brake},
        {"truck.brake.motor", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.motor_brake},
        {"truck.brake.retarder", NIL, SCS_VALUE_TYPE_u32, F0, cb_u32, &s.retarder_level},
        {"truck.odometer", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.odometer},
        {"truck.navigation.distance", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.nav_distance},
        {"truck.navigation.time", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.nav_time},
        {"truck.navigation.speed.limit", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.nav_speed_limit},
        {"truck.wear.engine", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.wear_engine},
        {"truck.wear.transmission", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.wear_transmission},
        {"truck.wear.cabin", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.wear_cabin},
        {"truck.wear.chassis", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.wear_chassis},
        {"truck.wear.wheels", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.wear_wheels},
        {"truck.battery.voltage", NIL, SCS_VALUE_TYPE_float, F0, cb_float, &s.battery_voltage},
        {"truck.engine.enabled", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.engine_enabled},
        {"truck.electric.enabled", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.electric_enabled},
        {"truck.lblinker", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.lblinker},
        {"truck.rblinker", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.rblinker},
        {"truck.light.lblinker", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.light_lblinker},
        {"truck.light.rblinker", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.light_rblinker},
        {"truck.hazard.warning", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.hazard},
        {"truck.light.parking", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.light_parking},
        {"truck.light.beam.low", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.light_low},
        {"truck.light.beam.high", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.light_high},
        {"truck.light.brake", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.light_brake},
        {"truck.light.reverse", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.light_reverse},
        {"truck.wipers", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.wipers},
        {"truck.differential_lock", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.differential_lock},
        {"truck.lift_axle", NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &s.lift_axle},
    };
    for (scs_u32_t w = 0; w < E2A_MAX_WHEELS; ++w) {
        regs.push_back({"truck.wheel.steering", w, SCS_VALUE_TYPE_float, F0, cb_wheel_float, s.wheel_steering});
        regs.push_back({"truck.wheel.on_ground", w, SCS_VALUE_TYPE_bool, F0, cb_wheel_bool, s.wheel_on_ground});
    }
    static char trailer_names[E2A_MAX_TRAILERS][8][64];
    for (int t = 0; t < E2A_MAX_TRAILERS; ++t) {
        e2a_trailer_t &tr = s.trailer[t];
        const char *suffix[8] = {"connected", "world.placement", "velocity.linear", "wear.chassis", "wear.wheels", "wear.body", "cargo.damage", nullptr};
        for (int k = 0; suffix[k]; ++k) snprintf(trailer_names[t][k], 64, "trailer.%d.%s", t, suffix[k]);
        regs.push_back({trailer_names[t][0], NIL, SCS_VALUE_TYPE_bool, F0, cb_bool, &tr.connected});
        regs.push_back({trailer_names[t][1], NIL, SCS_VALUE_TYPE_dplacement, F0, cb_dplacement, &tr.placement});
        regs.push_back({trailer_names[t][2], NIL, SCS_VALUE_TYPE_fvector, F0, cb_fvec, tr.local_velocity});
        regs.push_back({trailer_names[t][3], NIL, SCS_VALUE_TYPE_float, F0, cb_float, &tr.wear_chassis});
        regs.push_back({trailer_names[t][4], NIL, SCS_VALUE_TYPE_float, F0, cb_float, &tr.wear_wheels});
        regs.push_back({trailer_names[t][5], NIL, SCS_VALUE_TYPE_float, F0, cb_float, &tr.wear_body});
        regs.push_back({trailer_names[t][6], NIL, SCS_VALUE_TYPE_float, F0, cb_float, &tr.cargo_damage});
    }
    int failed = 0;
    for (const ChannelReg &r : regs) {
        if (p->register_for_channel(r.name, r.index, r.type, r.flags, r.cb, r.ctx) != SCS_RESULT_ok) {
            if (r.index == NIL || r.index == 0) log_msg(SCS_LOG_TYPE_warning, "channel %s[%u] not registered", r.name, r.index);
            ++failed;
        }
    }
    g_telemetry_up = true;
    publish();
    log_msg(SCS_LOG_TYPE_message, "telemetry up: game=%s v%u.%u, %d/%d channels ok, shm proto %d", p->common.game_id,
            SCS_GET_MAJOR_VERSION(p->common.game_version), SCS_GET_MINOR_VERSION(p->common.game_version),
            (int)regs.size() - failed, (int)regs.size(), ETS2AUTO_PROTO_VERSION);
    return SCS_RESULT_ok;
}

SCSAPI_VOID scs_telemetry_shutdown(void) {
    g_telemetry_up = false;
    g_stage.sdk_active = 0;
    publish();
}

// ---------------------------------------------------------------- input device
static scs_input_device_input_t g_inputs[AXIS_COUNT + BUTTON_COUNT];
static float g_sent_axes[E2A_MAX_AXES];
static uint8_t g_sent_buttons[E2A_MAX_BUTTONS];
static float g_want_axes[E2A_MAX_AXES];
static uint8_t g_want_buttons[E2A_MAX_BUTTONS];
static unsigned g_scan_pos = 0;  // next input index to examine in this frame
static bool g_force_all = false;

static SCSAPI_VOID input_active(const scs_u8_t active, const scs_context_t) {
    g_stage.input_active = active;
    log_msg(SCS_LOG_TYPE_message, "input device %s", active ? "active" : "inactive");
}

static void read_control() {
    bool live = false;
    if (g_ctrl) {
        // seqlock read: retry a few times if the bot is mid-write
        for (int attempt = 0; attempt < 4; ++attempt) {
            uint32_t s1 = g_ctrl->seq;
            if (s1 & 1u) { YieldProcessor(); continue; }
            MemoryBarrier();
            uint64_t hb = g_ctrl->heartbeat_ms;
            uint8_t en = g_ctrl->enabled, axen = g_ctrl->axes_enabled;
            float axes[E2A_MAX_AXES];
            uint8_t buttons[E2A_MAX_BUTTONS];
            memcpy(axes, (const void *)g_ctrl->axes, sizeof axes);
            memcpy(buttons, (const void *)g_ctrl->buttons, sizeof buttons);
            MemoryBarrier();
            if (g_ctrl->seq != s1) continue;
            uint64_t now = GetTickCount64();
            live = en && hb && now >= hb ? (now - hb) < 600 : (en && hb && hb > now);  // tolerate tiny clock skew
            for (unsigned i = 0; i < AXIS_COUNT; ++i) {
                float a = (live && axen) ? axes[i] : 0.f;
                if (!std::isfinite(a)) a = 0.f;
                g_want_axes[i] = a < -1.f ? -1.f : (a > 1.f ? 1.f : a);
            }
            for (unsigned i = 0; i < BUTTON_COUNT; ++i) g_want_buttons[i] = live ? (buttons[i] ? 1 : 0) : 0;
            if (live) {
                g_ctrl->frames_applied++;
                g_ctrl->last_seq_applied = s1;
            }
            return;
        }
    }
    // could not read a consistent snapshot: keep the previous wants (or release if never live)
    if (!g_ctrl) {
        memset(g_want_axes, 0, sizeof g_want_axes);
        memset(g_want_buttons, 0, sizeof g_want_buttons);
    }
}

static SCSAPI_RESULT input_event(scs_input_event_t *const event_info, const scs_u32_t flags, const scs_context_t) {
    if (flags & SCS_INPUT_EVENT_CALLBACK_FLAG_first_in_frame) {
        read_control();
        g_scan_pos = 0;
        g_force_all = (flags & SCS_INPUT_EVENT_CALLBACK_FLAG_first_after_activation) != 0;
    }
    const unsigned total = AXIS_COUNT + BUTTON_COUNT;
    while (g_scan_pos < total) {
        unsigned i = g_scan_pos++;
        if (i < AXIS_COUNT) {
            float want = g_want_axes[i];
            if (g_force_all || std::fabs(want - g_sent_axes[i]) > 1e-5f) {
                g_sent_axes[i] = want;
                event_info->input_index = i;
                event_info->value_float.value = want;
                return SCS_RESULT_ok;
            }
        } else {
            unsigned b = i - AXIS_COUNT;
            uint8_t want = g_want_buttons[b];
            if (want != g_sent_buttons[b] || (g_force_all && want)) {
                g_sent_buttons[b] = want;
                event_info->input_index = i;
                event_info->value_bool.value = want;
                return SCS_RESULT_ok;
            }
        }
    }
    return SCS_RESULT_not_found;
}

SCSAPI_RESULT scs_input_init(const scs_u32_t version, const scs_input_init_params_t *const params) {
    if (version != SCS_INPUT_VERSION_1_00) return SCS_RESULT_unsupported;
    const scs_input_init_params_v100_t *p = static_cast<const scs_input_init_params_v100_t *>(params);
    g_log = p->common.log;
    if (!ensure_shared()) {
        log_msg(SCS_LOG_TYPE_error, "input: cannot create shared memory (%lu)", GetLastError());
        return SCS_RESULT_generic_error;
    }
    for (unsigned i = 0; i < AXIS_COUNT; ++i) {
        g_inputs[i].name = AXIS_NAMES[i];
        g_inputs[i].display_name = AXIS_NAMES[i];
        g_inputs[i].value_type = SCS_VALUE_TYPE_float;
    }
    for (unsigned i = 0; i < BUTTON_COUNT; ++i) {
        g_inputs[AXIS_COUNT + i].name = BUTTON_NAMES[i];
        g_inputs[AXIS_COUNT + i].display_name = BUTTON_NAMES[i];
        g_inputs[AXIS_COUNT + i].value_type = SCS_VALUE_TYPE_bool;
    }
    scs_input_device_t dev;
    memset(&dev, 0, sizeof dev);
    dev.name = "ets2auto";
    dev.display_name = "ETS2 Auto";
    dev.type = SCS_INPUT_DEVICE_TYPE_semantical;
    dev.input_count = AXIS_COUNT + BUTTON_COUNT;
    dev.inputs = g_inputs;
    dev.callback_context = nullptr;
    dev.input_active_callback = input_active;
    dev.input_event_callback = input_event;
    if (p->register_device(&dev) != SCS_RESULT_ok) {
        log_msg(SCS_LOG_TYPE_error, "input: device registration failed");
        return SCS_RESULT_generic_error;
    }
    g_input_up = true;
    g_stage.input_registered = 1;
    log_msg(SCS_LOG_TYPE_message, "input device registered: %u axes, %u buttons", AXIS_COUNT, BUTTON_COUNT);
    return SCS_RESULT_ok;
}

SCSAPI_VOID scs_input_shutdown(void) {
    g_input_up = false;
    g_stage.input_registered = 0;
}

BOOL APIENTRY DllMain(HMODULE, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_DETACH) {
        if (g_telem) UnmapViewOfFile(g_telem);
        if (g_ctrl) UnmapViewOfFile(g_ctrl);
        if (g_telem_map) CloseHandle(g_telem_map);
        if (g_ctrl_map) CloseHandle(g_ctrl_map);
        g_telem = nullptr;
        g_ctrl = nullptr;
    }
    return TRUE;
}
