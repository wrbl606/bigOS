/*
 * ztos-pinpad: the first-boot lock-screen PIN keypad on the framebuffer and
 * the touchscreen, for a phone with no hardware keyboard.
 *
 * It draws a large 3x4 keypad (1-9, DEL, 0, OK), collects a 4-16 digit PIN
 * twice, and on a match prints the PIN on stdout for bigos.firstboot to hand
 * to zrn-passcode.  The PIN is never shown on the screen once typed and never
 * passed on a command line.  Exit 2 means no framebuffer/touchscreen (the
 * Python wizard then falls back to tty1 or the USB serial console).
 */
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <linux/fb.h>
#include <linux/input.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

/* ---- 5x7 bitmap font (uppercase, digits, a little punctuation) ---------- */

static const uint8_t *glyph(char c)
{
	static const uint8_t glyphs[][7] = {
		/* A */ {0x0e,0x11,0x11,0x1f,0x11,0x11,0x11},
		/* B */ {0x1e,0x11,0x11,0x1e,0x11,0x11,0x1e},
		/* C */ {0x0e,0x11,0x10,0x10,0x10,0x11,0x0e},
		/* D */ {0x1e,0x11,0x11,0x11,0x11,0x11,0x1e},
		/* E */ {0x1f,0x10,0x10,0x1e,0x10,0x10,0x1f},
		/* F */ {0x1f,0x10,0x10,0x1e,0x10,0x10,0x10},
		/* G */ {0x0e,0x11,0x10,0x17,0x11,0x11,0x0e},
		/* H */ {0x11,0x11,0x11,0x1f,0x11,0x11,0x11},
		/* I */ {0x0e,0x04,0x04,0x04,0x04,0x04,0x0e},
		/* J */ {0x07,0x02,0x02,0x02,0x02,0x12,0x0c},
		/* K */ {0x11,0x12,0x14,0x18,0x14,0x12,0x11},
		/* L */ {0x10,0x10,0x10,0x10,0x10,0x10,0x1f},
		/* M */ {0x11,0x1b,0x15,0x15,0x11,0x11,0x11},
		/* N */ {0x11,0x19,0x15,0x13,0x11,0x11,0x11},
		/* O */ {0x0e,0x11,0x11,0x11,0x11,0x11,0x0e},
		/* P */ {0x1e,0x11,0x11,0x1e,0x10,0x10,0x10},
		/* Q */ {0x0e,0x11,0x11,0x11,0x15,0x12,0x0d},
		/* R */ {0x1e,0x11,0x11,0x1e,0x14,0x12,0x11},
		/* S */ {0x0f,0x10,0x10,0x0e,0x01,0x01,0x1e},
		/* T */ {0x1f,0x04,0x04,0x04,0x04,0x04,0x04},
		/* U */ {0x11,0x11,0x11,0x11,0x11,0x11,0x0e},
		/* V */ {0x11,0x11,0x11,0x11,0x11,0x0a,0x04},
		/* W */ {0x11,0x11,0x11,0x15,0x15,0x1b,0x11},
		/* X */ {0x11,0x11,0x0a,0x04,0x0a,0x11,0x11},
		/* Y */ {0x11,0x11,0x0a,0x04,0x04,0x04,0x04},
		/* Z */ {0x1f,0x01,0x02,0x04,0x08,0x10,0x1f},
		/* 0 */ {0x0e,0x11,0x13,0x15,0x19,0x11,0x0e},
		/* 1 */ {0x04,0x0c,0x04,0x04,0x04,0x04,0x0e},
		/* 2 */ {0x0e,0x11,0x01,0x02,0x04,0x08,0x1f},
		/* 3 */ {0x1f,0x02,0x04,0x02,0x01,0x11,0x0e},
		/* 4 */ {0x02,0x06,0x0a,0x12,0x1f,0x02,0x02},
		/* 5 */ {0x1f,0x10,0x1e,0x01,0x01,0x11,0x0e},
		/* 6 */ {0x06,0x08,0x10,0x1e,0x11,0x11,0x0e},
		/* 7 */ {0x1f,0x01,0x02,0x04,0x08,0x08,0x08},
		/* 8 */ {0x0e,0x11,0x11,0x0e,0x11,0x11,0x0e},
		/* 9 */ {0x0e,0x11,0x11,0x0f,0x01,0x02,0x0c},
		/* - */ {0x00,0x00,0x00,0x1f,0x00,0x00,0x00},
		/* . */ {0x00,0x00,0x00,0x00,0x00,0x0c,0x0c},
		/* ! */ {0x04,0x04,0x04,0x04,0x04,0x00,0x04},
		/* : */ {0x00,0x0c,0x0c,0x00,0x0c,0x0c,0x00},
		/* ? */ {0x0e,0x11,0x01,0x02,0x04,0x00,0x04},
	};
	static const uint8_t blank[7] = {0};
	if (c >= 'A' && c <= 'Z') return glyphs[c - 'A'];
	if (c >= '0' && c <= '9') return glyphs[26 + (c - '0')];
	switch (c) {
	case '-': return glyphs[36];
	case '.': return glyphs[37];
	case '!': return glyphs[38];
	case ':': return glyphs[39];
	case '?': return glyphs[40];
	default: return blank;
	}
}

/* ---- framebuffer --------------------------------------------------------- */

struct fb {
	int fd;
	uint8_t *map;
	size_t len;
	struct fb_var_screeninfo v;
	struct fb_fix_screeninfo f;
	uint32_t *buf;
	int w, h;
};

static const uint32_t C_BG      = 0x0b1220;
static const uint32_t C_BTN     = 0x1b2c44;
static const uint32_t C_BTN_EDGE= 0x2d4a6b;
static const uint32_t C_ACCENT  = 0x0a84ff;
static const uint32_t C_TEXT    = 0xf2f7ff;
static const uint32_t C_DIM     = 0x8fa3bf;
static const uint32_t C_ERROR   = 0xff6b6b;

static bool fb_open(struct fb *fb, const char *path)
{
	memset(fb, 0, sizeof(*fb));
	fb->fd = open(path, O_RDWR | O_CLOEXEC);
	if (fb->fd < 0) return false;
	if (ioctl(fb->fd, FBIOGET_VSCREENINFO, &fb->v) < 0 ||
	    ioctl(fb->fd, FBIOGET_FSCREENINFO, &fb->f) < 0 ||
	    (fb->v.bits_per_pixel != 32 && fb->v.bits_per_pixel != 16) ||
	    fb->v.xres == 0 || fb->v.yres == 0) {
		close(fb->fd);
		fb->fd = -1;
		return false;
	}
	fb->len = (size_t)fb->f.line_length * fb->v.yres_virtual;
	if (fb->f.smem_len && fb->f.smem_len < fb->len) fb->len = fb->f.smem_len;
	fb->map = mmap(NULL, fb->len, PROT_READ | PROT_WRITE, MAP_SHARED, fb->fd, 0);
	if (fb->map == MAP_FAILED) {
		close(fb->fd);
		fb->fd = -1;
		fb->map = NULL;
		return false;
	}
	fb->w = (int)fb->v.xres;
	fb->h = (int)fb->v.yres;
	fb->buf = calloc((size_t)fb->w * fb->h, sizeof(uint32_t));
	if (!fb->buf) return false;
	return true;
}

static void fb_close(struct fb *fb)
{
	if (fb->buf) free(fb->buf);
	if (fb->map) munmap(fb->map, fb->len);
	if (fb->fd >= 0) close(fb->fd);
}

static inline void put_px(uint32_t *b, int w, int h, int x, int y, uint32_t c)
{
	if (x >= 0 && y >= 0 && x < w && y < h) b[(size_t)y * w + x] = c;
}

static void fill_rect(uint32_t *b, int w, int h, int x0, int y0, int x1, int y1, uint32_t c)
{
	if (x0 < 0) x0 = 0;
	if (y0 < 0) y0 = 0;
	if (x1 > w) x1 = w;
	if (y1 > h) y1 = h;
	for (int y = y0; y < y1; y++)
		for (int x = x0; x < x1; x++) b[(size_t)y * w + x] = c;
}

static void fill_circle(uint32_t *b, int w, int h, int cx, int cy, int r, uint32_t c)
{
	int r2 = r * r;
	for (int y = -r; y <= r; y++)
		for (int x = -r; x <= r; x++)
			if (x * x + y * y <= r2) put_px(b, w, h, cx + x, cy + y, c);
}

static void fill_round_rect(uint32_t *b, int w, int h, int x0, int y0, int x1, int y1, int r, uint32_t c)
{
	if (r > (x1 - x0) / 2) r = (x1 - x0) / 2;
	if (r > (y1 - y0) / 2) r = (y1 - y0) / 2;
	fill_rect(b, w, h, x0 + r, y0, x1 - r, y1, c);
	fill_rect(b, w, h, x0, y0 + r, x1, y1 - r, c);
	for (int cy = 0; cy < 2; cy++) {
		int cyy = cy ? y1 - r - 1 : y0 + r;
		for (int cx = 0; cx < 2; cx++) {
			int cxx = cx ? x1 - r - 1 : x0 + r;
			int r2 = r * r;
			for (int dy = -r; dy <= r; dy++)
				for (int dx = -r; dx <= r; dx++)
					if (dx * dx + dy * dy <= r2)
						put_px(b, w, h, cxx + dx, cyy + dy, c);
		}
	}
}

static int text_width(const char *s, int scale)
{
	return (int)strlen(s) * 6 * scale - scale;
}

static void draw_text(uint32_t *b, int w, int h, int x, int y, int scale, uint32_t c, const char *s)
{
	for (; *s; s++, x += 6 * scale) {
		unsigned char uc = (unsigned char)*s;
		const uint8_t *g = glyph((char)toupper(uc));
		for (int row = 0; row < 7; row++)
			for (int col = 0; col < 5; col++)
				if (g[row] & (0x10 >> col))
					fill_rect(b, w, h, x + col * scale, y + row * scale,
						  x + (col + 1) * scale, y + (row + 1) * scale, c);
	}
}

static void draw_text_centered(uint32_t *b, int w, int h, int y, int scale, uint32_t c, const char *s)
{
	int tw = text_width(s, scale);
	draw_text(b, w, h, (w - tw) / 2, y, scale, c, s);
}

static void fb_present(struct fb *fb)
{
	int bpp = fb->v.bits_per_pixel / 8;
	bool native = fb->v.bits_per_pixel == 32 && fb->v.red.offset == 16 &&
		fb->v.green.offset == 8 && fb->v.blue.offset == 0;
	for (int y = 0; y < fb->h; y++) {
		size_t off = (size_t)(fb->v.yoffset + y) * fb->f.line_length +
			(size_t)fb->v.xoffset * bpp;
		if (off + (size_t)fb->w * bpp > fb->len) break;
		uint8_t *dst = fb->map + off;
		const uint32_t *src = fb->buf + (size_t)y * fb->w;
		if (native) {
			memcpy(dst, src, (size_t)fb->w * 4);
			continue;
		}
		for (int x = 0; x < fb->w; x++) {
			uint32_t p = src[x];
			uint32_t rr = (p >> 16) & 0xff, gg = (p >> 8) & 0xff, bb = p & 0xff;
			uint32_t v = ((rr >> (8 - fb->v.red.length)) << fb->v.red.offset) |
				((gg >> (8 - fb->v.green.length)) << fb->v.green.offset) |
				((bb >> (8 - fb->v.blue.length)) << fb->v.blue.offset);
			if (bpp == 4) ((uint32_t *)dst)[x] = v;
			else ((uint16_t *)dst)[x] = (uint16_t)v;
		}
	}
}

/* ---- touchscreen --------------------------------------------------------- */

struct touch {
	int fd;
	int max_x, max_y;
	int slot, x, y;
	int down, slot_down;
	int press, hot;
};

/* the touchscreen can probe a moment after bigos-firstboot starts */
static int touch_open(struct touch *t)
{
	memset(t, 0, sizeof(*t));
	t->fd = -1;
	t->max_x = t->max_y = 4095;
	t->press = t->hot = -1;
	char model[128] = "";
	FILE *mf = fopen("/proc/device-tree/model", "re");
	if (mf) {
		fread(model, 1, sizeof(model) - 1, mf);
		fclose(mf);
	}
	bool starlte = strstr(model, "starlte") || strstr(model, "SM-G960");
	int attempts = starlte ? 150 : 1;
	for (int attempt = 0; attempt < attempts; attempt++) {
		glob_t g;
		if (glob("/dev/input/event*", 0, NULL, &g) == 0) {
			for (size_t i = 0; i < g.gl_pathc; i++) {
				int f = open(g.gl_pathv[i], O_RDONLY | O_NONBLOCK | O_CLOEXEC);
				if (f < 0) continue;
				char name[128] = "";
				unsigned long abs[(ABS_MAX + 1) / (8 * sizeof(long)) + 1] = {0};
				ioctl(f, EVIOCGNAME(sizeof(name) - 1), name);
				bool has_mt = ioctl(f, EVIOCGBIT(EV_ABS, sizeof(abs)), abs) >= 0 &&
					(abs[ABS_MT_POSITION_X / (8 * sizeof(long))] >>
					 (ABS_MT_POSITION_X % (8 * sizeof(long))) & 1);
				if ((strstr(name, "s6sy761") || has_mt) &&
				    strncmp(name, "gpio-keys", 9) != 0) {
					struct input_absinfo ax = {0}, ay = {0};
					if (ioctl(f, EVIOCGABS(ABS_MT_POSITION_X), &ax) == 0 && ax.maximum > ax.minimum)
						t->max_x = ax.maximum;
					if (ioctl(f, EVIOCGABS(ABS_MT_POSITION_Y), &ay) == 0 && ay.maximum > ay.minimum)
						t->max_y = ay.maximum;
					t->fd = f;
					globfree(&g);
					return 0;
				}
				close(f);
			}
			globfree(&g);
		}
		usleep(100000);
	}
	return -1;
}

/* ---- keypad layout and state --------------------------------------------- */

enum { PK_1, PK_2, PK_3, PK_4, PK_5, PK_6, PK_7, PK_8, PK_9, PK_DEL, PK_0, PK_OK, PK_N };
static const char *btn_label[PK_N] = {
	"1", "2", "3", "4", "5", "6", "7", "8", "9", "DEL", "0", "OK"
};

struct ui {
	struct fb fb;
	struct touch touch;
	char first[20], typed[20];
	int stage;		/* 0 new, 1 confirm */
	char msg[64];
	int msg_error;
};

static void layout(const struct fb *fb, int box[PK_N][4])
{
	int w = fb->w, h = fb->h;
	int margin = w * 7 / 100;
	int top = h * 32 / 100;
	int bottom = h * 95 / 100;
	int gap = w * 4 / 100;
	int cw = (w - 2 * margin - 2 * gap) / 3;
	int ch = (bottom - top - 3 * gap) / 4;
	for (int i = 0; i < PK_N; i++) {
		int r = i / 3, c = i % 3;
		box[i][0] = margin + c * (cw + gap);
		box[i][1] = top + r * (ch + gap);
		box[i][2] = box[i][0] + cw;
		box[i][3] = box[i][1] + ch;
	}
}

static int hit_button(const struct ui *u, int x, int y)
{
	int box[PK_N][4];
	layout(&u->fb, box);
	for (int i = 0; i < PK_N; i++)
		if (x >= box[i][0] && x < box[i][2] && y >= box[i][1] && y < box[i][3])
			return i;
	return -1;
}

static void draw(struct ui *u)
{
	struct fb *fb = &u->fb;
	int w = fb->w, h = fb->h;
	uint32_t *b = fb->buf;
	fill_rect(b, w, h, 0, 0, w, h, C_BG);

	int title_scale = w / 120;
	if (title_scale < 4) title_scale = 4;
	draw_text_centered(b, w, h, h * 5 / 100, title_scale, C_TEXT, "BIGOS");

	int title2 = w / 230;
	if (title2 < 3) title2 = 3;
	const char *head = u->stage == 0 ? "SET LOCK-SCREEN PIN" : "ENTER PIN AGAIN";
	draw_text_centered(b, w, h, h * 12 / 100, title2, C_TEXT, head);
	const char *sub = u->stage == 0 ? "4 TO 16 DIGITS" : "ONCE MORE TO CONFIRM";
	int subscale = w / 320;
	if (subscale < 2) subscale = 2;
	draw_text_centered(b, w, h, h * 16 / 100, subscale, C_DIM, sub);

	/* PIN dots */
	int n = (int)strlen(u->typed);
	int dot_r = w / 110;
	if (dot_r < 4) dot_r = 4;
	int spacing = w / 30;
	int total = (16 - 1) * spacing;
	int sx = w / 2 - total / 2;
	int cy = h * 24 / 100;
	for (int i = 0; i < 16; i++)
		fill_circle(b, w, h, sx + i * spacing, cy, i < n ? dot_r : dot_r / 3,
			    i < n ? C_ACCENT : C_BTN_EDGE);

	if (u->msg[0])
		draw_text_centered(b, w, h, h * 27 / 100, subscale,
				   u->msg_error ? C_ERROR : C_DIM, u->msg);

	int box[PK_N][4];
	layout(fb, box);
	for (int i = 0; i < PK_N; i++) {
		bool pressed = i == u->touch.press || i == u->touch.hot;
		bool ok = i == PK_OK;
		uint32_t fill = pressed ? C_ACCENT : (ok ? 0x1264a8 : C_BTN);
		uint32_t edge = pressed ? C_ACCENT : (ok ? 0x2a8be8 : C_BTN_EDGE);
		int x0 = box[i][0], y0 = box[i][1], x1 = box[i][2], y1 = box[i][3];
		int rad = (x1 - x0) / 7;
		fill_round_rect(b, w, h, x0, y0, x1, y1, rad, edge);
		fill_round_rect(b, w, h, x0 + 3, y0 + 3, x1 - 3, y1 - 3,
				rad > 3 ? rad - 3 : rad, fill);
		const char *lbl = btn_label[i];
		int sc = (strlen(lbl) == 1) ? (y1 - y0) / 11 : (x1 - x0) / 30;
		if (sc < 2) sc = 2;
		int tw = text_width(lbl, sc), th = 7 * sc;
		draw_text(b, w, h, x0 + (x1 - x0 - tw) / 2, y0 + (y1 - y0 - th) / 2,
			  sc, C_TEXT, lbl);
	}
	fb_present(fb);
}

static bool weak_pin(const char *s)
{
	static const char *weak[] = {"0000","1111","1234","4321","2222","9999","1212","0123"};
	for (size_t i = 0; i < sizeof(weak) / sizeof(weak[0]); i++)
		if (strcmp(s, weak[i]) == 0) return true;
	for (size_t i = 1; s[i]; i++)
		if (s[i] != s[0]) return false;
	return true;
}

static void activate(struct ui *u, int btn)
{
	if (btn < 0 || btn >= PK_N) return;
	size_t n = strlen(u->typed);
	u->msg[0] = 0;
	u->msg_error = 0;
	if (btn <= PK_9 || btn == PK_0) {
		/* PK_1..PK_9 are 1..9, PK_0 is 0 */
		char d = btn == PK_0 ? '0' : (char)('1' + btn);
		if (n < 16) {
			u->typed[n] = d;
			u->typed[n + 1] = 0;
		}
	} else if (btn == PK_DEL) {
		if (n) u->typed[n - 1] = 0;
	} else if (btn == PK_OK) {
		if (n < 4 || n > 16) {
			snprintf(u->msg, sizeof(u->msg), "PIN MUST BE 4 TO 16 DIGITS");
			u->msg_error = 1;
		} else if (weak_pin(u->typed) && u->stage == 0) {
			snprintf(u->msg, sizeof(u->msg), "THAT PIN IS TOO EASY, TRY ANOTHER");
			u->msg_error = 1;
			memset(u->typed, 0, sizeof(u->typed));
		} else if (u->stage == 0) {
			memcpy(u->first, u->typed, sizeof(u->first));
			memset(u->typed, 0, sizeof(u->typed));
			u->stage = 1;
		} else if (strcmp(u->first, u->typed) == 0) {
			printf("%s\n", u->typed);
			fflush(stdout);
			memset(u->first, 0, sizeof(u->first));
			memset(u->typed, 0, sizeof(u->typed));
			exit(0);
		} else {
			snprintf(u->msg, sizeof(u->msg), "PINS DID NOT MATCH, TRY AGAIN");
			u->msg_error = 1;
			memset(u->first, 0, sizeof(u->first));
			memset(u->typed, 0, sizeof(u->typed));
			u->stage = 0;
		}
	}
	draw(u);
}

static void touch_event(struct ui *u, const struct input_event *ev)
{
	struct touch *t = &u->touch;
	if (ev->type == EV_ABS) {
		switch (ev->code) {
		case ABS_MT_SLOT:
			t->slot = ev->value;
			if (t->slot < 0 || t->slot >= 32) t->slot = 0;
			break;
		case ABS_MT_TRACKING_ID:
			if (ev->value >= 0) {
				if (!t->down) {
					t->down = 1;
					t->slot_down = t->slot;
				}
			} else if (t->slot == t->slot_down) {
				t->down = 0;
			}
			break;
		case ABS_MT_POSITION_X:
			if (t->slot == 0 || t->down) t->x = ev->value;
			break;
		case ABS_MT_POSITION_Y:
			if (t->slot == 0 || t->down) t->y = ev->value;
			break;
		}
	} else if (ev->type == EV_SYN && ev->code == SYN_REPORT) {
		int px = (int)((long)t->x * (u->fb.w - 1) / (t->max_x ? t->max_x : 4095));
		int py = (int)((long)t->y * (u->fb.h - 1) / (t->max_y ? t->max_y : 4095));
		if (px < 0) px = 0;
		if (py < 0) py = 0;
		if (px >= u->fb.w) px = u->fb.w - 1;
		if (py >= u->fb.h) py = u->fb.h - 1;
		int hit = hit_button(u, px, py);
		if (t->down && t->press < 0) {
			t->press = hit;
			t->hot = hit;
			draw(u);
		} else if (t->down) {
			if (hit != t->hot) { t->hot = hit; draw(u); }
		} else if (t->press >= 0) {
			int btn = t->press;
			t->press = t->hot = -1;
			if (hit == btn) activate(u, btn);
			else draw(u);
		}
	}
}

int main(int argc, char **argv)
{
	(void)argc; (void)argv;
	signal(SIGPIPE, SIG_IGN);
	struct ui u;
	memset(&u, 0, sizeof(u));
	if (!fb_open(&u.fb, getenv("ZTOS_PINPAD_FB") ? getenv("ZTOS_PINPAD_FB") : "/dev/fb0")) {
		/* could not allocate buffer: close fd/map */
		if (u.fb.buf) free(u.fb.buf);
		if (u.fb.map) munmap(u.fb.map, u.fb.len);
		if (u.fb.fd >= 0) close(u.fb.fd);
		return 2;
	}
	if (touch_open(&u.touch) < 0) {
		fb_close(&u.fb);
		return 2;
	}
	draw(&u);
	struct input_event ev;
	for (;;) {
		struct pollfd pfd = { .fd = u.touch.fd, .events = POLLIN };
		int r = poll(&pfd, 1, -1);
		if (r < 0) {
			if (errno == EINTR) continue;
			break;
		}
		ssize_t got = read(u.touch.fd, &ev, sizeof(ev));
		if (got == (ssize_t)sizeof(ev)) {
			touch_event(&u, &ev);
		} else if (got < 0 && errno != EAGAIN && errno != EINTR) {
			break;
		}
	}
	close(u.touch.fd);
	fb_close(&u.fb);
	return 1;
}
