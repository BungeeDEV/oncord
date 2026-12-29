// SPDX-License-Identifier: GPL-3.0-or-later
// Parts are based on Vencord's UserVoiceShow (index.tsx), GPL-3.0-or-later,
// Copyright (c) 2023 Vendicated and contributors.
// Other parts are based on phoecord's user_voice_show.rs, GPL-3.0-or-later,
// Copyright (C) 2026 Cheterin Group. Changed for oncord, December 2026.
// plugin.py writes native-voice-marks.txt: "user id<TAB>on", "muted", "deaf" or "locked", then a space and the channel's
// id; and "channel id<TAB>?" (there is more to look up), "+" (a click opens it) or "-", then the tooltip.

#include "../../preload/native/member_list.h"
#include "../../preload/native/mouse.h"
#include "../../preload/native/panel.h"
#include "../../preload/native/chat_bar.h"
#include "../../preload/native/person_card.h"

static struct cr_table *uvl_file;

static void uvl_ask(const char *what, uint64_t id) {
    char command[40];
    snprintf(command, sizeof command, "%s %llu", what, (unsigned long long)id);
    panel_request("UserVoiceShow", command);
}

static const char *uvl_line(uint64_t user) {   // its text stays for good
    const char *line = cr_get(uvl_file, user);
    return line && *line ? line : NULL;
}
static uint64_t uvl_channel(const char *line) {
    const char *id = line ? strchr(line, ' ') : NULL;
    return id ? strtoull(id + 1, NULL, 10) : 0;
}

// Everyone whose mark was drawn. A clear box over the mark has the tooltip and hears the mouse.
#define UVL_PEOPLE 1024
#define UVL_ASK_MS 15000
static struct {
    uint64_t user;
    const char *shown;       // the tooltip
    long long asked;
    uint32_t turn;
} uvl_people[UVL_PEOPLE];
static int uvl_tips, uvl_over = -1, uvl_pressed = -1;

static int uvl_place(uint64_t user) {
    size_t i = cr_slot(user, UVL_PEOPLE - 1);
    for (size_t n = 0; n < UVL_PEOPLE; n++, i = (i + 1) & (UVL_PEOPLE - 1)) {
        if (!uvl_people[i].user) uvl_people[i].user = user;
        if (uvl_people[i].user == user) return (int)i;
    }
    return -1;   // shortcut: no tooltip for the 1025th person, make room if anyone ever sees that
}

// The box reads its tooltip when it's drawn. Only one that's open needs the row made again for a new text.
static uint64_t uvl_value(uint64_t server, uint64_t user) {
    static int was_on;
    (void)server;
    int on = native_on("UserVoiceShow");
    if (on && !was_on) panel_request("UserVoiceShow", "marks");   // the file is as old as the switch
    was_on = on;
    const char *line = on ? uvl_line(user) : NULL;
    if (!line) return 0;
    int which = uvl_tips ? uvl_place(user) : -1;
    const char *room = which < 0 ? NULL : cr_get(uvl_file, uvl_channel(line));
    if (!room) return (uint8_t)*line;
    if (*room == '?' && (!uvl_people[which].asked || oncord_now_ms() - uvl_people[which].asked > UVL_ASK_MS)) {
        uvl_people[which].asked = oncord_now_ms();
        uvl_ask("shown", user);
    }
    if (which == uvl_over && uvl_people[which].shown != room) uvl_people[which].shown = room, uvl_people[which].turn++;
    return (uint8_t)*line | (uint64_t)uvl_people[which].turn << 8;
}

static void uvl_open(int which, const struct ms_event *e) {
    uint64_t channel = uvl_channel(uvl_line(uvl_people[which].user));
    const char *room = cr_get(uvl_file, channel);
    struct pc_click go = {.channel = channel, .window = e->window};
    if (!room || *room == '-' || !pc_opens_channels()) return;
    int opened = pc_run(&go, e->app);   // not inside LOG, which skips its arguments when logging is off
    LOG("UserVoiceShow: %s\n", opened ? "opened a channel" : "couldn't open a channel");
}

static void uvl_heard(int which, const struct ms_event *e) {
    if (e->kind == MS_DOWN) uvl_pressed = which;
    if (e->kind == MS_UP && uvl_pressed == which) {
        uvl_pressed = -1;
        if (e->over) uvl_open(which, e);
    }
    if (e->kind != MS_MOVE) return;
    if (e->over && uvl_over != which) uvl_ask("person", uvl_people[which].user);
    if (e->over) uvl_over = which;
    else if (uvl_over == which) uvl_over = -1;
}

static void uvl_box(bx_box box, int which) {
    bx_box ear;
    char id[32], tip[2560];   // plugin.py's longest line fits: Rust needs whole UTF-8
    const char *room = cr_get(uvl_file, uvl_channel(uvl_line(uvl_people[which].user)));
    uint8_t *s = bx_new(ear);
    if (!s) return;
    cr_put(s, BX_SIZE, 2, 1);
    cr_put(s, BX_SIZE + 8, 2, 1);
    if (!room || !*room) {   // just left: the mark goes with the next look at the file
        memcpy(box, ear, sizeof(bx_box));
        return;
    }
    uvl_people[which].shown = room;
    if (*room != '-' && pc_opens_channels()) s[MS_CURSOR] = MS_HAND;
    ms_alone(ear);
    ms_listen(ear, uvl_heard, which);
    snprintf(id, sizeof id, "oncord-voice-%d", which);
    snprintf(tip, sizeof tip, "%s", room + 1);
    for (char *c = tip; (c = strchr(c, 0x1f));) *c = '\n';
    cb_tip_on(box, ear, keep(id), keep(tip));
}

static void *uvl_with_tip(void *icon) {
    int which = uvl_tips ? uvl_place(ml_row.user) : -1;
    void *ear = which < 0 ? NULL : cr_node_new();
    uint8_t *s = ear ? cr_node_style(&ear) : NULL;
    if (!s) return icon;
    s[CR_S_POSITION] = 1;
    for (int k = 0; k < 4; k++) cr_put(s, CR_S_INSET + 8 * (size_t)k, 0, 0);
    ms_node(ear, uvl_box, which);
    return cr_add(icon, ear);
}

static void *uvl_draw(uint64_t value, void **cx) {
    char kind = (char)value;
    const char *icon = kind == 'l' ? "icons/VoiceLock.svg" : kind == 'd' ? "icons/HeadphonesSlash.svg"
        : kind == 'm'                                                    ? "icons/MicrophoneSlash.svg"
                                                                         : "icons/VoiceNormal.svg";
    return uvl_with_tip(ml_icon(icon, bx_colour(cx, "icon-subtle", 0x949ba4ff), 16));
}

static void uvl_install(const struct native_build *b) {
    uvl_file = cr_table("native-voice-marks.txt");
    if (ml_after_names(b, 2, uvl_value, uvl_draw)) fprintf(stderr, "[oncord] UserVoiceShow: couldn't mark names in the member list\n");
    else LOG("UserVoiceShow: in the member list\n");
}

static void uvt_install(const struct native_build *b) {
    cr_styles(b, UVT_NODE_STYLE);
    if (!cb_tip) cb_tip = (cb_tip_fn)NATIVE_AT(b, UVT_TIP);
    uvl_tips = !bx_use(b, UVT_TEXT_NEW, UVT_TEXT_ANY, UVT_STYLE_DEBUG) && !ms_use(b, UVT_NODE_DATA, UVT_NODE_RARE, UVT_IS_OVER) &&
        fits(B, DIV_NEW) && fits(B, DIV_INTO_ANY);
    LOG("UserVoiceShow: %s\n", uvl_tips ? "tooltips on the marks" : "no tooltips on the marks");
}
