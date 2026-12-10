// Always use Windows GUI subsystem so neither debug nor release builds pop a console window.
#![cfg_attr(windows, windows_subsystem = "windows")]

fn main() {
    hpm_opt_desktop_lib::run()
}
