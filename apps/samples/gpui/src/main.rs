// SPDX-License-Identifier: GPL-3.0-or-later
// bigOS UI toolkit comparison sample: GPUI (Zed's Rust UI framework).

use std::time::{Duration, Instant};

use gpui::{
    div, prelude::*, px, relative, rgb, size, App, Bounds, Context, FontWeight, SharedString, Task,
    Window, WindowBounds, WindowDecorations, WindowOptions,
};
use gpui_platform::application;

const NOTES: [&str; 12] = [
    "Signed update channels for package and boot artifacts",
    "Offline rollback to the previous root snapshot",
    "Panfrost AFBC repacking stays in the device layer",
    "First-boot PIN provisioning uses the passcode vault",
    "Sandboxed app UIDs get private state directories",
    "Wayland surfaces share the compositor frame clock",
    "Touch scrolling with kinetic deceleration",
    "System fonts and high-DPI scaling",
    "Virtual keyboard and IME integration",
    "Portal-based file chooser access",
    "Accessibility tree bridged to AT-SPI",
    "Low-memory footprint on 4 GB devices",
];

struct UpdatesSample {
    status: SharedString,
    detail: SharedString,
    progress: f32,
    pulse: f32,
    bench: bool,
    frames: u64,
    report_at: Instant,
    _ticker: Task<()>,
}

impl UpdatesSample {
    fn new(cx: &mut Context<Self>) -> Self {
        let ticker = cx.spawn(async move |this, cx| {
            let start = Instant::now();
            loop {
                cx.background_executor()
                    .timer(Duration::from_millis(16))
                    .await;
                let pulse = (start.elapsed().as_secs_f64() / 1.4).fract() as f32;
                if this
                    .update(cx, |this, cx| {
                        this.pulse = pulse;
                        cx.notify();
                    })
                    .is_err()
                {
                    break;
                }
            }
        });

        Self {
            status: "Update available".into(),
            detail: "0.2.3-BETA-1.3 · 48 MB · signed".into(),
            progress: 0.35,
            pulse: 0.0,
            bench: std::env::var("BIGOS_SAMPLE_FPS").is_ok_and(|v| v == "1"),
            frames: 0,
            report_at: Instant::now(),
            _ticker: ticker,
        }
    }

    fn action_button(
        &self,
        id: &'static str,
        label: &'static str,
        primary: bool,
    ) -> gpui::Stateful<gpui::Div> {
        let border = if primary {
            rgb(0x60a5fa)
        } else {
            rgb(0x334155)
        };
        let background = if primary {
            rgb(0x3b82f6)
        } else {
            rgb(0x243040)
        };
        div()
            .id(id)
            .flex_1()
            .h(px(40.))
            .flex()
            .items_center()
            .justify_center()
            .rounded(px(10.))
            .border_1()
            .border_color(border)
            .bg(background)
            .text_color(rgb(0xffffff))
            .text_sm()
            .font_weight(FontWeight::BOLD)
            .cursor_pointer()
            .child(label)
    }
}

impl Render for UpdatesSample {
    fn render(&mut self, _window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        if self.bench {
            self.frames += 1;
            let elapsed = self.report_at.elapsed();
            if elapsed >= Duration::from_secs(1) {
                let seconds = elapsed.as_secs_f64();
                eprintln!(
                    "sample-fps framework=gpui frames={} seconds={:.2} fps={:.1}",
                    self.frames,
                    seconds,
                    self.frames as f64 / seconds
                );
                self.frames = 0;
                self.report_at = Instant::now();
            }
        }

        let mut notes = div()
            .id("notes")
            .flex()
            .flex_col()
            .gap_2()
            .flex_1()
            .min_h(px(0.))
            .overflow_y_scroll();
        for (index, note) in NOTES.iter().enumerate() {
            notes = notes.child(
                div()
                    .flex_none()
                    .h(px(54.))
                    .w_full()
                    .flex()
                    .items_center()
                    .px_4()
                    .rounded(px(12.))
                    .border_1()
                    .border_color(rgb(0x1f2933))
                    .bg(rgb(0x12171d))
                    .text_sm()
                    .text_color(rgb(0xcbd5e1))
                    .truncate()
                    .child(format!("{:02}  {}", index + 1, note)),
            );
        }

        let progress = self.progress.clamp(0.0, 1.0);
        let percent = (progress * 100.0).round() as i32;
        let pulse = self.pulse.clamp(0.0, 1.0);

        div()
            .size_full()
            .flex()
            .flex_col()
            .gap(px(14.))
            .p(px(18.))
            .bg(rgb(0x0b0d10))
            .text_color(rgb(0xe5edf5))
            // Header.
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap(px(10.))
                    .child(
                        div()
                            .flex_1()
                            .text_size(px(30.))
                            .font_weight(FontWeight::BOLD)
                            .text_color(rgb(0xf8fafc))
                            .child("Updates"),
                    )
                    .child(
                        div()
                            .px_3()
                            .py_1()
                            .rounded_full()
                            .bg(rgb(0x8b5cf6))
                            .text_color(rgb(0xffffff))
                            .text_size(px(12.))
                            .font_weight(FontWeight::BOLD)
                            .child("GPUI"),
                    ),
            )
            .child(
                div()
                    .text_sm()
                    .text_color(rgb(0x94a3b8))
                    .child("bigOS sample · GPUI + wgpu on Wayland"),
            )
            // Update card.
            .child(
                div()
                    .flex()
                    .flex_col()
                    .gap(px(9.))
                    .p_4()
                    .rounded(px(18.))
                    .border_1()
                    .border_color(rgb(0x273241))
                    .bg(rgb(0x151a21))
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .gap_2()
                            .child(div().size(px(9.)).rounded_full().bg(rgb(0x3b82f6)))
                            .child(
                                div()
                                    .flex_1()
                                    .text_size(px(18.))
                                    .font_weight(FontWeight::BOLD)
                                    .text_color(rgb(0xf8fafc))
                                    .child(self.status.clone()),
                            )
                            .child(
                                div()
                                    .text_size(px(14.))
                                    .font_weight(FontWeight::BOLD)
                                    .text_color(rgb(0x93c5fd))
                                    .child(format!("{}%", percent)),
                            ),
                    )
                    .child(
                        div()
                            .text_sm()
                            .text_color(rgb(0x94a3b8))
                            .child(self.detail.clone()),
                    )
                    .child(
                        div()
                            .relative()
                            .w_full()
                            .h(px(10.))
                            .rounded_full()
                            .bg(rgb(0x1f2937))
                            .overflow_hidden()
                            .child(
                                div()
                                    .absolute()
                                    .left(relative(0.))
                                    .top(px(0.))
                                    .h_full()
                                    .w(relative(progress))
                                    .rounded_full()
                                    .bg(rgb(0x3b82f6)),
                            )
                            .child(
                                div()
                                    .absolute()
                                    .left(relative(pulse * 0.82))
                                    .top(px(0.))
                                    .w(px(56.))
                                    .h_full()
                                    .rounded_full()
                                    .bg(rgb(0xbfdbfe))
                                    .opacity(0.75),
                            ),
                    )
                    .child(
                        div()
                            .flex()
                            .gap_2()
                            .child(self.action_button("check", "Check", false).on_click(
                                cx.listener(|this, _, _, cx| {
                                    this.status = "Up to date".into();
                                    this.detail = "0.2.3-BETA-1.3 · checked just now".into();
                                    this.progress = 0.0;
                                    cx.notify();
                                }),
                            ))
                            .child(self.action_button("download", "Download", false).on_click(
                                cx.listener(|this, _, _, cx| {
                                    this.status = "Downloading update".into();
                                    this.detail = "0.2.3-BETA-1.3 · 33 MB / 48 MB".into();
                                    this.progress = 0.68;
                                    cx.notify();
                                }),
                            ))
                            .child(self.action_button("install", "Install", true).on_click(
                                cx.listener(|this, _, _, cx| {
                                    this.status = "Ready to install".into();
                                    this.detail = "Restart before boot artifacts change".into();
                                    this.progress = 1.0;
                                    cx.notify();
                                }),
                            )),
                    ),
            )
            .child(
                div()
                    .text_size(px(11.))
                    .font_weight(FontWeight::BOLD)
                    .text_color(rgb(0x64748b))
                    .child("RELEASE NOTES"),
            )
            .child(notes)
            .child(
                div()
                    .w_full()
                    .text_size(px(11.))
                    .text_color(rgb(0x475569))
                    .text_center()
                    .child("Drag to scroll · GPUI sample 0.1.0"),
            )
    }
}

fn main() {
    application().run(|cx: &mut App| {
        let bounds = Bounds::centered(None, size(px(360.), px(740.)), cx);
        cx.open_window(
            WindowOptions {
                window_bounds: Some(WindowBounds::Windowed(bounds)),
                window_decorations: Some(WindowDecorations::Server),
                titlebar: Some(gpui::TitlebarOptions {
                    title: Some("Updates — GPUI Sample".into()),
                    appears_transparent: false,
                    traffic_light_position: None,
                }),
                app_id: Some("com.bigos.sample.gpui".into()),
                ..Default::default()
            },
            |_window, cx| cx.new(|cx| UpdatesSample::new(cx)),
        )
        .detach_and_log_err(cx);
        cx.activate(true);
    });
}
