// SPDX-License-Identifier: GPL-3.0-or-later
// bigOS UI toolkit comparison sample: Slint.

slint::include_modules!();

use std::cell::Cell;
use std::rc::Rc;
use std::time::{Duration, Instant};

use slint::ComponentHandle;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let ui = AppWindow::new()?;
    slint::set_xdg_app_id("com.bigos.sample.slint")?;

    {
        let weak = ui.as_weak();
        ui.on_check(move || {
            if let Some(ui) = weak.upgrade() {
                ui.set_status_text("Up to date".into());
                ui.set_detail_text("0.2.3-BETA-1.3 · checked just now".into());
                ui.set_percent_text("0%".into());
                ui.set_fraction(0.0);
            }
        });
    }
    {
        let weak = ui.as_weak();
        ui.on_download(move || {
            if let Some(ui) = weak.upgrade() {
                ui.set_status_text("Downloading update".into());
                ui.set_detail_text("0.2.3-BETA-1.3 · 33 MB / 48 MB".into());
                ui.set_percent_text("68%".into());
                ui.set_fraction(0.68);
            }
        });
    }
    {
        let weak = ui.as_weak();
        ui.on_install(move || {
            if let Some(ui) = weak.upgrade() {
                ui.set_status_text("Ready to install".into());
                ui.set_detail_text("Restart before boot artifacts change".into());
                ui.set_percent_text("100%".into());
                ui.set_fraction(1.0);
            }
        });
    }

    // Animate the shimmer and, with BIGOS_SAMPLE_FPS=1, report the timer tick
    // rate. Slint's winit backend drives the redraw from the compositor.
    let timer = slint::Timer::default();
    let weak = ui.as_weak();
    let start = Instant::now();
    let bench = std::env::var("BIGOS_SAMPLE_FPS").is_ok_and(|v| v == "1");
    let frames = Rc::new(Cell::new(0_u64));
    let last = Rc::new(Cell::new(Instant::now()));
    timer.start(
        slint::TimerMode::Repeated,
        Duration::from_millis(16),
        move || {
            let Some(ui) = weak.upgrade() else {
                return;
            };
            let pulse = (start.elapsed().as_secs_f64() / 1.4).fract() as f32;
            ui.set_pulse(pulse);

            if bench {
                frames.set(frames.get() + 1);
                let elapsed = last.get().elapsed();
                if elapsed >= Duration::from_secs(1) {
                    let seconds = elapsed.as_secs_f64();
                    eprintln!(
                        "sample-fps framework=slint frames={} seconds={:.2} fps={:.1}",
                        frames.get(),
                        seconds,
                        frames.get() as f64 / seconds
                    );
                    frames.set(0);
                    last.set(Instant::now());
                }
            }
        },
    );

    ui.run()?;
    Ok(())
}
