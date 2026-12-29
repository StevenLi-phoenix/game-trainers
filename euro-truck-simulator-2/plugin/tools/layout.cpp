#include <cstdio>
#include <cstddef>
#include "ets2auto_shared.h"
#define O(T, f) printf(#T "." #f " %zu\n", offsetof(T, f))
int main() {
    printf("e2a_telemetry_t %zu\ne2a_control_t %zu\ne2a_trailer_t %zu\n", sizeof(e2a_telemetry_t), sizeof(e2a_control_t), sizeof(e2a_trailer_t));
    O(e2a_telemetry_t, placement); O(e2a_telemetry_t, speed); O(e2a_telemetry_t, wheel_steering); O(e2a_telemetry_t, truck_brand_id);
    O(e2a_telemetry_t, trailer); O(e2a_telemetry_t, job_active); O(e2a_telemetry_t, job_income); O(e2a_telemetry_t, event_seq);
    O(e2a_telemetry_t, configs); O(e2a_control_t, axes); O(e2a_control_t, buttons); O(e2a_control_t, axis_names); O(e2a_control_t, frames_applied);
}
