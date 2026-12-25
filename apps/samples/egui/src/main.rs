// SPDX-License-Identifier: GPL-3.0-or-later
// bigOS UI toolkit comparison sample: egui / eframe.

use std::time::{Duration, Instant};

use eframe::egui::{
    self, Align, Button, Color32, CornerRadius, FontId, Frame, Layout, Margin, RichText, Sense,
    Stroke, Vec2,
};

const BG: Color32 = Color32::from_rgb(0x0b, 0x0d, 0x10);
const CARD: Color32 = Color32::from_rgb(0x15, 0x1a, 0x21);
const CARD_BORDER: Color32 = Color32::from_rgb(0x27, 0x32, 0x41);
const TITLE: Color32 = Color32::from_rgb(0xf8, 0xfa, 0xfc);
const TEXT: Color32 = Color32::from_rgb(0xe5, 0xed, 0xf5);
const MUTED: Color32 = Color32::from_rgb(0x94, 0xa3, 0xb8);
const SECTION: Color32 = Color32::from_rgb(0x64, 0x74, 0x8b);
const FOOTER: Color32 = Color32::from_rgb(0x47, 0x55, 0x69);
const ACCENT: Color32 = Color32::from_rgb(0x3b, 0x82, 0xf6);
const ACCENT_HOVER: Color32 = Color32::from_rgb(0x25, 0x63, 0xeb);
const ACCENT_BORDER: Color32 = Color32::from_rgb(0x60, 0xa5, 0xfa);
const ACCENT_TEXT: Color32 = Color32::from_rgb(0x93, 0xc5, 0xfd);
const ROW: Color32 = Color32::from_rgb(0x12, 0x17, 0x1d);
const ROW_BORDER: Color32 = Color32::from_rgb(0x1f, 0x29, 0x33);
const ROW_TEXT: Color32 = Color32::from_rgb(0xcb, 0xd5, 0xe1);
const TRACK: Color32 = Color32::from_rgb(0x1f, 0x29, 0x37);
const BUTTON_BG: Color32 = Color32::from_rgb(0x24, 0x30, 0x40);
const BUTTON_BORDER: Color32 = Color32::from_rgb(0x33, 0x41, 0x55);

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
    status: String,
    detail: String,
    progress: f32,
    pulse: f32,
    start: Instant,
    bench: bool,
    frames: u64,
    report_at: Instant,
}

impl UpdatesSample {
    fn new(cc: &eframe::CreationContext<'_>) -> Self {
        let mut visuals = egui::Visuals::dark();
        visuals.panel_fill = BG;
        visuals.window_fill = CARD;
        visuals.extreme_bg_color = TRACK;
        visuals.override_text_color = Some(TEXT);
        visuals.widgets.inactive.weak_bg_fill = BUTTON_BG;
        visuals.widgets.inactive.bg_fill = BUTTON_BG;
        visuals.widgets.inactive.bg_stroke = Stroke::new(1.0, BUTTON_BORDER);
        visuals.widgets.inactive.fg_stroke = Stroke::new(1.0, TEXT);
        visuals.widgets.inactive.corner_radius = CornerRadius::same(10);
        visuals.widgets.hovered.weak_bg_fill = Color32::from_rgb(0x33, 0x41, 0x55);
        visuals.widgets.hovered.bg_fill = Color32::from_rgb(0x33, 0x41, 0x55);
        visuals.widgets.active.weak_bg_fill = ACCENT_HOVER;
        visuals.widgets.active.bg_fill = ACCENT_HOVER;
        cc.egui_ctx.set_visuals(visuals);

        Self {
            status: "Update available".into(),
            detail: "0.2.3-BETA-1.3 · 48 MB · signed".into(),
            progress: 0.35,
            pulse: 0.0,
            start: Instant::now(),
            bench: std::env::var("BIGOS_SAMPLE_FPS").is_ok_and(|v| v == "1"),
            frames: 0,
            report_at: Instant::now(),
        }
    }

    fn set_state(&mut self, status: &str, detail: &str, progress: f32) {
        self.status = status.into();
        self.detail = detail.into();
        self.progress = progress;
    }
}

impl eframe::App for UpdatesSample {
    fn logic(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        // Continuous animation for the FPS bake-off. A real app would only
        // request repaints while something is moving.
        self.pulse = (self.start.elapsed().as_secs_f32() / 1.4).fract();
        ctx.request_repaint_after(Duration::from_millis(16));

        if self.bench {
            self.frames += 1;
            let elapsed = self.report_at.elapsed();
            if elapsed >= Duration::from_secs(1) {
                let seconds = elapsed.as_secs_f64();
                eprintln!(
                    "sample-fps framework=egui frames={} seconds={:.2} fps={:.1}",
                    self.frames,
                    seconds,
                    self.frames as f64 / seconds
                );
                self.frames = 0;
                self.report_at = Instant::now();
            }
        }
    }

    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        egui::CentralPanel::default()
            .frame(Frame::new().fill(BG).inner_margin(18.0))
            .show(ui, |ui| {
                ui.spacing_mut().item_spacing = Vec2::ZERO;

                // Header.
                ui.horizontal(|ui| {
                    ui.label(
                        RichText::new("Updates")
                            .font(FontId::proportional(30.0))
                            .strong()
                            .color(TITLE),
                    );
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        Frame::new()
                            .fill(Color32::from_rgb(0xf5, 0x9e, 0x0b))
                            .corner_radius(14.0)
                            .inner_margin(Margin::symmetric(12, 6))
                            .show(ui, |ui| {
                                ui.label(
                                    RichText::new("egui")
                                        .size(12.0)
                                        .strong()
                                        .color(Color32::from_rgb(0x24, 0x14, 0x02)),
                                );
                            });
                    });
                });

                ui.add_space(4.0);
                ui.label(
                    RichText::new("bigOS sample · egui/eframe + glow (OpenGL ES)")
                        .size(13.0)
                        .color(MUTED),
                );
                ui.add_space(14.0);

                // Update card.
                Frame::new()
                    .fill(CARD)
                    .stroke(Stroke::new(1.0, CARD_BORDER))
                    .corner_radius(18.0)
                    .inner_margin(16.0)
                    .show(ui, |ui| {
                        ui.set_width(ui.available_width());
                        ui.spacing_mut().item_spacing = Vec2::ZERO;

                        ui.horizontal(|ui| {
                            ui.label(RichText::new("●").size(13.0).color(ACCENT_TEXT));
                            ui.label(
                                RichText::new(self.status.clone())
                                    .font(FontId::proportional(18.0))
                                    .strong()
                                    .color(TITLE),
                            );
                            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                ui.label(
                                    RichText::new(format!(
                                        "{}%",
                                        (self.progress * 100.0).round() as i32
                                    ))
                                    .size(14.0)
                                    .strong()
                                    .color(ACCENT_TEXT),
                                );
                            });
                        });

                        ui.add_space(5.0);
                        ui.label(RichText::new(self.detail.clone()).size(13.0).color(MUTED));
                        ui.add_space(10.0);

                        // Progress bar with an animated shimmer.
                        let (rect, _) = ui.allocate_exact_size(
                            Vec2::new(ui.available_width(), 10.0),
                            Sense::hover(),
                        );
                        let radius = 5.0;
                        ui.painter().rect_filled(rect, radius, TRACK);
                        let progress = self.progress.clamp(0.0, 1.0);
                        if progress > 0.0 {
                            let fill = egui::Rect::from_min_size(
                                rect.min,
                                Vec2::new(
                                    (rect.width() * progress).max(rect.height()),
                                    rect.height(),
                                ),
                            );
                            ui.painter().rect_filled(fill, radius, ACCENT);
                        }
                        let shimmer_width = 56.0_f32.min(rect.width());
                        let shimmer_x = rect.left() + (rect.width() - shimmer_width) * self.pulse;
                        let shimmer = egui::Rect::from_min_size(
                            egui::pos2(shimmer_x, rect.top()),
                            Vec2::new(shimmer_width, rect.height()),
                        );
                        ui.painter().rect_filled(
                            shimmer,
                            radius,
                            Color32::from_rgba_unmultiplied(0xbf, 0xdb, 0xfe, 190),
                        );

                        ui.add_space(10.0);
                        ui.horizontal(|ui| {
                            ui.spacing_mut().item_spacing.x = 8.0;
                            let button_width = ((ui.available_width() - 16.0) / 3.0).max(48.0);
                            let button_size = Vec2::new(button_width, 40.0);

                            let check = ui.add_sized(
                                button_size,
                                Button::new(RichText::new("Check").size(13.0).strong().color(TEXT))
                                    .fill(BUTTON_BG)
                                    .stroke(Stroke::new(1.0, BUTTON_BORDER))
                                    .corner_radius(10.0),
                            );
                            if check.clicked() {
                                self.set_state(
                                    "Up to date",
                                    "0.2.3-BETA-1.3 · checked just now",
                                    0.0,
                                );
                            }

                            let download = ui.add_sized(
                                button_size,
                                Button::new(
                                    RichText::new("Download").size(13.0).strong().color(TEXT),
                                )
                                .fill(BUTTON_BG)
                                .stroke(Stroke::new(1.0, BUTTON_BORDER))
                                .corner_radius(10.0),
                            );
                            if download.clicked() {
                                self.set_state(
                                    "Downloading update",
                                    "0.2.3-BETA-1.3 · 33 MB / 48 MB",
                                    0.68,
                                );
                            }

                            let install = ui.add_sized(
                                button_size,
                                Button::new(
                                    RichText::new("Install")
                                        .size(13.0)
                                        .strong()
                                        .color(Color32::WHITE),
                                )
                                .fill(ACCENT)
                                .stroke(Stroke::new(1.0, ACCENT_BORDER))
                                .corner_radius(10.0),
                            );
                            if install.clicked() {
                                self.set_state(
                                    "Ready to install",
                                    "Restart before boot artifacts change",
                                    1.0,
                                );
                            }
                        });
                    });

                ui.add_space(14.0);
                ui.label(
                    RichText::new("RELEASE NOTES")
                        .size(11.0)
                        .strong()
                        .color(SECTION),
                );
                ui.add_space(8.0);

                // Scrollable release notes.
                let scroll_height = (ui.available_height() - 24.0).max(80.0);
                egui::ScrollArea::vertical()
                    .id_salt("notes")
                    .max_height(scroll_height)
                    .auto_shrink([false, false])
                    .show(ui, |ui| {
                        ui.spacing_mut().item_spacing.y = 8.0;
                        for (index, note) in NOTES.iter().enumerate() {
                            Frame::new()
                                .fill(ROW)
                                .stroke(Stroke::new(1.0, ROW_BORDER))
                                .corner_radius(12.0)
                                .inner_margin(Margin::symmetric(14, 0))
                                .show(ui, |ui| {
                                    ui.set_min_height(52.0);
                                    ui.set_width(ui.available_width());
                                    ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
                                        ui.label(
                                            RichText::new(format!("{:02}  {}", index + 1, note))
                                                .size(13.0)
                                                .color(ROW_TEXT),
                                        );
                                    });
                                });
                        }
                    });

                ui.add_space(4.0);
                ui.vertical_centered(|ui| {
                    ui.label(
                        RichText::new("Drag to scroll · egui sample 0.1.0")
                            .size(11.0)
                            .color(FOOTER),
                    );
                });
            });
    }
}

fn main() -> eframe::Result {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_title("Updates — egui Sample")
            .with_inner_size([360.0, 740.0])
            .with_min_inner_size([320.0, 480.0])
            .with_decorations(false)
            .with_app_id("com.bigos.sample.egui"),
        renderer: eframe::Renderer::Glow,
        ..Default::default()
    };
    eframe::run_native(
        "bigOS egui Sample",
        options,
        Box::new(|cc| Ok(Box::new(UpdatesSample::new(cc)))),
    )
}
