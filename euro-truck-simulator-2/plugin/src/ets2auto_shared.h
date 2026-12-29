// Shared-memory protocol between the ETS2 plugin (ets2auto.dll) and the Python bot.
// Mirrored by ets2bot/shm.py (ctypes). pack(4), little-endian. Bump ETS2AUTO_PROTO_VERSION on any change.
#pragma once
#include <stdint.h>

#define ETS2AUTO_TELEM_NAME L"Local\\ETS2AutoTelemetry"
#define ETS2AUTO_CTRL_NAME L"Local\\ETS2AutoControl"
#define ETS2AUTO_PROTO_VERSION 4

#define E2A_STR 64
#define E2A_MAX_EVENTS 32
#define E2A_MAX_WHEELS 16
#define E2A_MAX_TRAILERS 4
#define E2A_MAX_BUTTONS 320
#define E2A_MAX_AXES 32
#define E2A_NAME 24
#define E2A_MAX_CONFIGS 12

#pragma pack(push, 4)

typedef struct {
    double x, y, z;
    float heading, pitch, roll;  // SCS euler, fractions of a full turn; heading 0 = north(-z), 0.25 = west(-x)
} e2a_placement_t;

typedef struct {
    uint8_t connected;
    uint8_t cfg_valid;
    uint8_t _pad[2];
    e2a_placement_t placement;
    float local_velocity[3];
    float wear_chassis, wear_wheels, wear_body, cargo_damage;
    float hook_position[3];
    uint32_t wheel_count;
    float wheel_pos[E2A_MAX_WHEELS][3];
    char id[E2A_STR];
    char cargo_accessory_id[E2A_STR];
    char body_type[E2A_STR];
    char license_plate[E2A_STR];
} e2a_trailer_t;

typedef struct {
    uint32_t seq;
    uint32_t game_time;
    char id[32];
    char data[480];  // "key=value;key=value;"
} e2a_event_t;

typedef struct {
    uint32_t seq;  // bumps whenever this config is updated
    char id[32];
    char data[1500];
} e2a_config_dump_t;

typedef struct {
    uint32_t version;
    volatile uint32_t seq;  // seqlock: odd while the plugin is writing
    uint64_t frame;
    uint64_t write_tick_ms;  // GetTickCount64() at the last publish

    uint8_t sdk_active;
    uint8_t paused;
    uint8_t input_active;
    uint8_t input_registered;
    uint32_t game_time;  // in-game minutes
    int32_t rest_stop;   // minutes until the next rest is needed
    int32_t mandatory_break;
    float local_scale;
    uint64_t render_time_us;
    uint64_t simulation_time_us;
    uint64_t paused_simulation_time_us;
    char game_id[16];
    char game_name[E2A_STR];
    uint32_t game_version;
    uint32_t telemetry_version;

    e2a_placement_t placement;
    float local_velocity[3];
    float local_angular_velocity[3];
    float local_acceleration[3];
    float speed;
    float engine_rpm;
    int32_t gear;
    int32_t displayed_gear;
    float input_steering, input_throttle, input_brake, input_clutch;
    float effective_steering, effective_throttle, effective_brake, effective_clutch;
    float cruise_control;
    float fuel, fuel_avg_consumption, fuel_range;
    float adblue;
    float air_pressure;
    float brake_temperature;
    float odometer;
    float nav_distance;
    float nav_time;
    float nav_speed_limit;
    float wear_engine, wear_transmission, wear_cabin, wear_chassis, wear_wheels;
    float battery_voltage;
    uint32_t retarder_level;
    uint8_t parking_brake, motor_brake, engine_enabled, electric_enabled;
    uint8_t lblinker, rblinker, light_lblinker, light_rblinker;
    uint8_t hazard, light_parking, light_low, light_high;
    uint8_t light_brake, light_reverse, wipers, fuel_warning;
    uint8_t air_pressure_warning, air_pressure_emergency, differential_lock, lift_axle;
    float wheel_steering[E2A_MAX_WHEELS];
    uint8_t wheel_on_ground[E2A_MAX_WHEELS];

    uint8_t truck_cfg_valid;
    uint8_t _pad1[3];
    char truck_brand_id[E2A_STR];
    char truck_brand[E2A_STR];
    char truck_id[E2A_STR];
    char truck_name[E2A_STR];
    float fuel_capacity;
    float rpm_limit;
    uint32_t gears_forward, gears_reverse;
    uint32_t retarder_steps;
    float cabin_position[3];
    float head_position[3];
    float hook_position[3];
    uint32_t wheel_count;
    float wheel_pos[E2A_MAX_WHEELS][3];
    float wheel_radius[E2A_MAX_WHEELS];
    uint8_t wheel_steerable[E2A_MAX_WHEELS];

    e2a_trailer_t trailer[E2A_MAX_TRAILERS];

    uint8_t job_active;
    uint8_t job_special;
    uint8_t job_cargo_loaded;
    uint8_t _pad2;
    char job_cargo_id[E2A_STR];
    char job_cargo[E2A_STR];
    char job_src_city_id[E2A_STR];
    char job_src_city[E2A_STR];
    char job_src_company_id[E2A_STR];
    char job_src_company[E2A_STR];
    char job_dst_city_id[E2A_STR];
    char job_dst_city[E2A_STR];
    char job_dst_company_id[E2A_STR];
    char job_dst_company[E2A_STR];
    char job_market[E2A_STR];
    uint64_t job_income;
    uint32_t job_delivery_time;
    uint32_t job_planned_distance_km;
    float job_cargo_mass;

    uint32_t event_seq;  // events written so far; event n lives in events[n % E2A_MAX_EVENTS]
    e2a_event_t events[E2A_MAX_EVENTS];

    uint32_t config_count;
    e2a_config_dump_t configs[E2A_MAX_CONFIGS];
} e2a_telemetry_t;

// Written by the bot, read by the plugin at the start of every render frame.
typedef struct {
    uint32_t version;       // written by plugin
    volatile uint32_t seq;  // bot: odd while writing
    uint64_t heartbeat_ms;  // bot: GetTickCount64(); stale (>600 ms) => plugin releases all inputs
    uint8_t enabled;        // bot: master switch
    uint8_t axes_enabled;   // bot: inject float axes
    uint8_t _pad[2];
    uint32_t axis_count;    // plugin
    uint32_t button_count;  // plugin
    float axes[E2A_MAX_AXES];        // bot
    uint8_t buttons[E2A_MAX_BUTTONS];  // bot: held state
    char axis_names[E2A_MAX_AXES][E2A_NAME];      // plugin
    char button_names[E2A_MAX_BUTTONS][E2A_NAME];  // plugin
    uint64_t frames_applied;  // plugin: frames in which control data was consumed
    uint32_t last_seq_applied;  // plugin
} e2a_control_t;

#pragma pack(pop)
