// The two structs ndi_helper.swift hands to libndi, declared here so Swift
// gets their exact C layout. Field order and types follow the NDI SDK's
// Processing.NDI.structs.h and Processing.NDI.Send.h; nothing of the SDK is
// shipped with Campus Captions - the library is loaded at run time from
// wherever the operator installed it (see relay/ndi.py).
#include <stdbool.h>
#include <stdint.h>

typedef struct {
    const char *p_ndi_name;
    const char *p_groups;
    bool clock_video;
    bool clock_audio;
} ndi_send_create_t;

typedef struct {
    int xres, yres;
    int FourCC;
    int frame_rate_N, frame_rate_D;
    float picture_aspect_ratio;
    int frame_format_type;
    int64_t timecode;
    uint8_t *p_data;
    int line_stride_in_bytes;
    const char *p_metadata;
    int64_t timestamp;
} ndi_video_frame_v2_t;
