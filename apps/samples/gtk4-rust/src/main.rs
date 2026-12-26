// SPDX-License-Identifier: GPL-3.0-or-later
// bigOS UI toolkit comparison sample: GTK4 + Rust.

use std::cell::Cell;
use std::rc::Rc;
use std::time::{Duration, Instant};

use gtk::prelude::*;
use gtk::{
    Align, Application, ApplicationWindow, Box as GtkBox, Button, CssProvider, DrawingArea, Label,
    Orientation, PolicyType, ScrolledWindow,
};
use gtk4 as gtk;

const APP_ID: &str = "com.bigos.sample.gtk4";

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

const CSS: &str = r#"
window {
    background-color: #0b0d10;
    color: #e5edf5;
}
.root {
    padding-top: 18px;
    padding-bottom: 18px;
    padding-left: 18px;
    padding-right: 18px;
}
.title {
    font-size: 30px;
    font-weight: 800;
    color: #f8fafc;
}
.subtitle {
    color: #94a3b8;
    font-size: 13px;
}
.frame-badge {
    background-color: #3584e4;
    color: #06111f;
    padding-top: 5px;
    padding-bottom: 5px;
    padding-left: 11px;
    padding-right: 11px;
    border-radius: 14px;
    font-size: 12px;
    font-weight: 700;
}
.card {
    background-color: #151a21;
    border: 1px solid #273241;
    border-radius: 18px;
    padding: 16px;
}
.status {
    font-size: 18px;
    font-weight: 700;
    color: #f8fafc;
}
.percent {
    color: #93c5fd;
    font-size: 14px;
    font-weight: 700;
}
.muted {
    color: #94a3b8;
    font-size: 13px;
}
.section {
    color: #64748b;
    font-size: 11px;
    font-weight: 700;
}
.row {
    background-color: #12171d;
    border: 1px solid #1f2933;
    border-radius: 12px;
    padding: 14px;
    color: #cbd5e1;
    font-size: 13px;
}
.footer {
    color: #475569;
    font-size: 11px;
}
button {
    background-image: none;
    background-color: #243040;
    color: #e5edf5;
    border: 1px solid #334155;
    border-radius: 10px;
    padding-top: 10px;
    padding-bottom: 10px;
    padding-left: 8px;
    padding-right: 8px;
    font-size: 13px;
    font-weight: 700;
}
button:hover {
    background-image: none;
    background-color: #334155;
}
button:active {
    background-image: none;
    background-color: #1e3a8a;
}
button > label {
    color: #e5edf5;
}
button.primary {
    background-image: none;
    background-color: #3b82f6;
    border-color: #60a5fa;
    color: #ffffff;
}
button.primary > label {
    color: #ffffff;
}
button.primary:hover {
    background-image: none;
    background-color: #2563eb;
}
scrolledwindow {
    background-color: transparent;
}
"#;

fn install_css() {
    let provider = CssProvider::new();
    provider.load_from_string(CSS);
    if let Some(display) = gtk::gdk::Display::default() {
        gtk::style_context_add_provider_for_display(
            &display,
            &provider,
            gtk::STYLE_PROVIDER_PRIORITY_APPLICATION,
        );
    }
}

fn rounded_rect(cr: &gtk::cairo::Context, x: f64, y: f64, w: f64, h: f64, radius: f64) {
    use std::f64::consts::{FRAC_PI_2, PI};
    let r = radius.min(w / 2.0).min(h / 2.0).max(0.0);
    cr.new_sub_path();
    cr.arc(x + w - r, y + r, r, -FRAC_PI_2, 0.0);
    cr.arc(x + w - r, y + h - r, r, 0.0, FRAC_PI_2);
    cr.arc(x + r, y + h - r, r, FRAC_PI_2, PI);
    cr.arc(x + r, y + r, r, PI, 3.0 * FRAC_PI_2);
    cr.close_path();
}

fn build_ui(app: &Application) {
    install_css();

    let window = ApplicationWindow::builder()
        .application(app)
        .title("Updates — GTK4 Sample")
        .default_width(360)
        .default_height(740)
        .decorated(false)
        .build();

    let root = GtkBox::new(Orientation::Vertical, 14);
    root.add_css_class("root");

    // Header.
    let header = GtkBox::new(Orientation::Horizontal, 10);
    let title = Label::new(Some("Updates"));
    title.add_css_class("title");
    title.set_hexpand(true);
    title.set_halign(Align::Start);
    let badge = Label::new(Some("GTK4 + Rust"));
    badge.add_css_class("frame-badge");
    badge.set_halign(Align::Center);
    header.append(&title);
    header.append(&badge);
    root.append(&header);

    let subtitle = Label::new(Some("bigOS sample · gtk4-rs over native Wayland"));
    subtitle.add_css_class("subtitle");
    subtitle.set_halign(Align::Start);
    root.append(&subtitle);

    // Update card.
    let card = GtkBox::new(Orientation::Vertical, 9);
    card.add_css_class("card");

    let status_row = GtkBox::new(Orientation::Horizontal, 8);
    let dot = Label::new(Some("●"));
    dot.add_css_class("percent");
    let status = Label::new(Some("Update available"));
    status.add_css_class("status");
    status.set_hexpand(true);
    status.set_halign(Align::Start);
    let percent = Label::new(Some("35%"));
    percent.add_css_class("percent");
    status_row.append(&dot);
    status_row.append(&status);
    status_row.append(&percent);
    card.append(&status_row);

    let detail = Label::new(Some("0.2.3-BETA-1.3 · 48 MB · signed"));
    detail.add_css_class("muted");
    detail.set_halign(Align::Start);
    card.append(&detail);

    // Custom progress bar: a determinate fill plus an animated shimmer bar.
    let progress_state = Rc::new(Cell::new(0.35_f64));
    let pulse_state = Rc::new(Cell::new(0.0_f64));
    let progress_bar = DrawingArea::new();
    progress_bar.set_hexpand(true);
    progress_bar.set_size_request(-1, 10);
    let progress_draw = progress_state.clone();
    let pulse_draw = pulse_state.clone();
    progress_bar.set_draw_func(move |_area, cr, width, height| {
        let w = width as f64;
        let h = height as f64;
        let radius = h / 2.0;

        cr.set_source_rgb(
            0x1f as f64 / 255.0,
            0x29 as f64 / 255.0,
            0x37 as f64 / 255.0,
        );
        rounded_rect(cr, 0.0, 0.0, w, h, radius);
        let _ = cr.fill();

        let fraction = progress_draw.get().clamp(0.0, 1.0);
        if fraction > 0.0 {
            cr.set_source_rgb(
                0x3b as f64 / 255.0,
                0x82 as f64 / 255.0,
                0xf6 as f64 / 255.0,
            );
            rounded_rect(cr, 0.0, 0.0, (w * fraction).max(h), h, radius);
            let _ = cr.fill();
        }

        let shimmer_width = 56.0_f64.min(w);
        let x = (w - shimmer_width) * pulse_draw.get().clamp(0.0, 1.0);
        cr.set_source_rgba(0.75, 0.86, 1.0, 0.75);
        rounded_rect(cr, x, 0.0, shimmer_width, h, radius);
        let _ = cr.fill();
    });
    card.append(&progress_bar);

    // Actions.
    let actions = GtkBox::new(Orientation::Horizontal, 8);
    actions.set_homogeneous(true);
    let check = Button::with_label("Check");
    let download = Button::with_label("Download");
    let install = Button::with_label("Install");
    install.add_css_class("primary");
    actions.append(&check);
    actions.append(&download);
    actions.append(&install);
    card.append(&actions);

    let update_labels = {
        let status = status.clone();
        let detail = detail.clone();
        let percent = percent.clone();
        let progress_state = progress_state.clone();
        let progress_bar = progress_bar.clone();
        move |status_text: &str, detail_text: &str, fraction: f64| {
            status.set_text(status_text);
            detail.set_text(detail_text);
            progress_state.set(fraction);
            percent.set_text(&format!("{}%", (fraction * 100.0).round() as i32));
            progress_bar.queue_draw();
        }
    };
    let update_labels = Rc::new(update_labels);
    {
        let update_labels = update_labels.clone();
        check.connect_clicked(move |_| {
            update_labels("Up to date", "0.2.3-BETA-1.3 · checked just now", 0.0);
        });
    }
    {
        let update_labels = update_labels.clone();
        download.connect_clicked(move |_| {
            update_labels("Downloading update", "0.2.3-BETA-1.3 · 33 MB / 48 MB", 0.68);
        });
    }
    {
        let update_labels = update_labels.clone();
        install.connect_clicked(move |_| {
            update_labels(
                "Ready to install",
                "Restart before boot artifacts change",
                1.0,
            );
        });
    }
    root.append(&card);

    let section = Label::new(Some("RELEASE NOTES"));
    section.add_css_class("section");
    section.set_halign(Align::Start);
    root.append(&section);

    // Scrollable release notes.
    let rows = GtkBox::new(Orientation::Vertical, 8);
    rows.set_hexpand(true);
    for (i, note) in NOTES.iter().enumerate() {
        let row = Label::new(Some(&format!("{:02}  {}", i + 1, note)));
        row.add_css_class("row");
        row.set_xalign(0.0);
        row.set_hexpand(true);
        row.set_ellipsize(gtk::pango::EllipsizeMode::End);
        rows.append(&row);
    }
    let scroll = ScrolledWindow::new();
    scroll.set_policy(PolicyType::Never, PolicyType::Automatic);
    scroll.set_hexpand(true);
    scroll.set_vexpand(true);
    scroll.set_child(Some(&rows));
    root.append(&scroll);

    let footer = Label::new(Some("Drag to scroll · GTK4 sample 0.1.0"));
    footer.add_css_class("footer");
    footer.set_halign(Align::Center);
    root.append(&footer);

    window.set_child(Some(&root));

    // Drive the shimmer from the GTK frame clock so the sample generates one
    // frame per compositor tick. With BIGOS_SAMPLE_FPS=1 it reports how many
    // frame-clock callbacks were delivered each second.
    let start = Instant::now();
    let pulse_tick = pulse_state.clone();
    let progress_bar_tick = progress_bar.clone();
    let bench = std::env::var("BIGOS_SAMPLE_FPS").is_ok_and(|v| v == "1");
    let frames = Rc::new(Cell::new(0_u64));
    let last = Rc::new(Cell::new(Instant::now()));
    window.add_tick_callback(move |_widget, _clock| {
        let pulse = (start.elapsed().as_secs_f64() / 1.4).fract();
        pulse_tick.set(pulse);
        progress_bar_tick.queue_draw();

        if bench {
            frames.set(frames.get() + 1);
            let elapsed = last.get().elapsed();
            if elapsed >= Duration::from_secs(1) {
                let seconds = elapsed.as_secs_f64();
                eprintln!(
                    "sample-fps framework=gtk4 frames={} seconds={:.2} fps={:.1}",
                    frames.get(),
                    seconds,
                    frames.get() as f64 / seconds
                );
                frames.set(0);
                last.set(Instant::now());
            }
        }
        gtk::glib::ControlFlow::Continue
    });

    window.present();
}

fn main() -> gtk::glib::ExitCode {
    let app = Application::builder().application_id(APP_ID).build();
    app.connect_activate(build_ui);
    app.run()
}
