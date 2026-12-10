//! Multi-resolution / multi-DPI window sizing, state persistence, off-screen rescue, and native theme sync.

use serde::{Deserialize, Serialize};
use std::fs;
use std::path::Path;
use tauri::{LogicalSize, PhysicalPosition, Position, Size, Theme, WebviewWindow};

pub const MIN_LOGICAL_WIDTH: f64 = 960.0;
pub const MIN_LOGICAL_HEIGHT: f64 = 620.0;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WindowState {
    pub x: i32,
    pub y: i32,
    pub width: f64,
    pub height: f64,
    pub maximized: bool,
    #[serde(default)]
    pub dark_theme: bool,
    #[serde(default)]
    pub has_geometry: bool,
}

impl Default for WindowState {
    fn default() -> Self {
        Self {
            x: 0,
            y: 0,
            width: 1360.0,
            height: 860.0,
            maximized: false,
            dark_theme: false,
            has_geometry: false,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct AdaptiveTarget {
    pub logical_width: f64,
    pub logical_height: f64,
    pub maximize: bool,
}

/// Pure sizing rule based on logical work area (physical work area / DPI scale factor).
pub fn compute_adaptive_target(work_w: f64, work_h: f64) -> AdaptiveTarget {
    // Compact or high-DPI laptops (e.g. 1080p@125% -> 1536x824, 1080p@150% -> 1280x680):
    // open maximized so engineering charts & sidebars have full room.
    if work_w <= 1480.0 || work_h <= 840.0 {
        return AdaptiveTarget {
            logical_width: (work_w * 0.92).max(MIN_LOGICAL_WIDTH).min(work_w.max(MIN_LOGICAL_WIDTH)),
            logical_height: (work_h * 0.92).max(MIN_LOGICAL_HEIGHT).min(work_h.max(MIN_LOGICAL_HEIGHT)),
            maximize: true,
        };
    }

    // Standard / 2K / 4K monitors: ~84% x 85% of logical work area, clamped to an ergonomic ceiling.
    let target_w = (work_w * 0.84).clamp(1120.0, 1560.0).min((work_w - 32.0).max(MIN_LOGICAL_WIDTH));
    let target_h = (work_h * 0.85).clamp(720.0, 940.0).min((work_h - 32.0).max(MIN_LOGICAL_HEIGHT));
    AdaptiveTarget {
        logical_width: target_w,
        logical_height: target_h,
        maximize: false,
    }
}

pub fn state_file_path(data_dir: &Path) -> std::path::PathBuf {
    data_dir.join("window_state.json")
}

pub fn load_window_state(data_dir: &Path) -> Option<WindowState> {
    let path = state_file_path(data_dir);
    let raw = fs::read_to_string(path).ok()?;
    serde_json::from_str::<WindowState>(&raw).ok()
}

pub fn save_window_state(data_dir: &Path, state: &WindowState) {
    let path = state_file_path(data_dir);
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(json) = serde_json::to_string_pretty(state) {
        let tmp = path.with_extension("json.tmp");
        if fs::write(&tmp, json).is_ok() {
            let _ = fs::rename(&tmp, &path);
        }
    }
}

pub fn update_saved_theme(data_dir: &Path, dark: bool) {
    let mut st = load_window_state(data_dir).unwrap_or_default();
    st.dark_theme = dark;
    save_window_state(data_dir, &st);
}

pub fn capture_and_save(window: &WebviewWindow, data_dir: &Path) {
    let prev = load_window_state(data_dir).unwrap_or_default();
    let maximized = window.is_maximized().unwrap_or(false);
    let scale = window.scale_factor().unwrap_or(1.0).max(0.5);

    let mut next = WindowState {
        maximized,
        dark_theme: prev.dark_theme,
        has_geometry: true,
        ..prev
    };

    // Only overwrite normal geometry when not maximized or minimized
    let minimized = window.is_minimized().unwrap_or(false);
    if !maximized && !minimized {
        if let (Ok(pos), Ok(size)) = (window.outer_position(), window.inner_size()) {
            let lw = (size.width as f64) / scale;
            let lh = (size.height as f64) / scale;
            if lw >= MIN_LOGICAL_WIDTH * 0.8 && lh >= MIN_LOGICAL_HEIGHT * 0.8 {
                next.x = pos.x;
                next.y = pos.y;
                next.width = lw;
                next.height = lh;
            }
        }
    }
    save_window_state(data_dir, &next);
}

fn is_rect_visible_on_any_monitor(window: &WebviewWindow, state: &WindowState) -> bool {
    let Ok(monitors) = window.available_monitors() else {
        return false;
    };

    for m in monitors {
        let scale = m.scale_factor().max(0.5);
        let work = m.work_area();
        let left = work.position.x as f64;
        let top = work.position.y as f64;
        let right = left + work.size.width as f64;
        let bottom = top + work.size.height as f64;

        let cx = (state.x as f64) + (state.width * scale) * 0.5;
        let cy = (state.y as f64) + (48.0 * scale);

        if cx >= left + 24.0 && cx <= right - 24.0 && cy >= top && cy <= bottom - 40.0 {
            return true;
        }
    }
    false
}

/// Apply saved geometry (with unplugged-monitor rescue) or adaptive first-run sizing based on
/// the primary monitor's logical work area (accounting for DPI scaling and taskbar).
pub fn apply_adaptive_layout(window: &WebviewWindow, data_dir: &Path) {
    let _ = window.set_min_size(Some(Size::Logical(LogicalSize::new(
        MIN_LOGICAL_WIDTH,
        MIN_LOGICAL_HEIGHT,
    ))));

    if let Some(saved) = load_window_state(data_dir) {
        let _ = window.set_theme(Some(if saved.dark_theme {
            Theme::Dark
        } else {
            Theme::Light
        }));
        if saved.has_geometry
            && saved.width >= MIN_LOGICAL_WIDTH
            && saved.height >= MIN_LOGICAL_HEIGHT
            && is_rect_visible_on_any_monitor(window, &saved)
        {
            let _ = window.set_size(Size::Logical(LogicalSize::new(saved.width, saved.height)));
            let _ = window.set_position(Position::Physical(PhysicalPosition::new(saved.x, saved.y)));
            if saved.maximized {
                let _ = window.maximize();
            }
            return;
        }
    }

    // First run (or previous monitor disconnected): compute adaptive size from primary logical work area
    if let Ok(Some(monitor)) = window.primary_monitor() {
        let scale = monitor.scale_factor().max(0.5);
        let work = monitor.work_area();
        let work_w = (work.size.width as f64) / scale;
        let work_h = (work.size.height as f64) / scale;

        let target = compute_adaptive_target(work_w, work_h);
        let _ = window.set_size(Size::Logical(LogicalSize::new(
            target.logical_width,
            target.logical_height,
        )));

        if target.maximize {
            let _ = window.center();
            let _ = window.maximize();
        } else {
            let phys_w = (target.logical_width * scale).round() as i32;
            let phys_h = (target.logical_height * scale).round() as i32;
            let pos_x = work.position.x + ((work.size.width as i32 - phys_w) / 2).max(0);
            let pos_y = work.position.y + ((work.size.height as i32 - phys_h) / 2).max(0);
            let _ = window.set_position(Position::Physical(PhysicalPosition::new(pos_x, pos_y)));
        }
        return;
    }

    let _ = window.set_size(Size::Logical(LogicalSize::new(1360.0, 860.0)));
    let _ = window.center();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn high_dpi_1080p_laptop_starts_maximized() {
        // 1920x1080 @ 150% minus taskbar -> ~1280x688 logical
        let t = compute_adaptive_target(1280.0, 688.0);
        assert!(t.maximize);
        // 1920x1080 @ 125% minus taskbar -> ~1536x824 logical
        let t125 = compute_adaptive_target(1536.0, 824.0);
        assert!(t125.maximize);
    }

    #[test]
    fn desktop_2k_and_4k_clamp_ergonomically() {
        // 2560x1440 @ 125% minus taskbar -> ~2048x1113 logical
        let t2k = compute_adaptive_target(2048.0, 1113.0);
        assert!(!t2k.maximize);
        assert_eq!(t2k.logical_width, 1560.0);
        assert_eq!(t2k.logical_height, 940.0);

        // 1920x1080 @ 100% minus taskbar -> ~1920x1032 logical
        let t1080 = compute_adaptive_target(1920.0, 1032.0);
        assert!(!t1080.maximize);
        assert!(t1080.logical_width <= 1560.0 && t1080.logical_width >= 1500.0);
        assert!(t1080.logical_height <= 940.0 && t1080.logical_height >= 850.0);
    }
}
