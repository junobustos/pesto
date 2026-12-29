//! First-launch setup for a non-technical user.
//!
//! The regular flow never names the container runtime. Technical output stays
//! in a details log that the user can open on demand.

use serde::Serialize;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub enum SetupPhase {
    Idle,
    Checking,
    NeedsSetup,
    GettingReady,
    NeedsRestart,
    Downloading,
    Starting,
    Ready,
    Failed,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SetupView {
    pub phase: SetupPhase,
    pub sentence: String,
    pub progress: u8,
    pub show_setup: bool,
    pub show_progress: bool,
    pub can_retry: bool,
}

pub fn step_sentence(phase: SetupPhase) -> &'static str {
    match phase {
        SetupPhase::Idle | SetupPhase::Checking => "Looking for Pesto on this computer.",
        SetupPhase::NeedsSetup => "Pesto is not set up on this computer yet.",
        SetupPhase::GettingReady => "Getting things ready",
        SetupPhase::NeedsRestart => {
            "Setup needs a restart. Restart this computer, then open Pesto again."
        }
        SetupPhase::Downloading => "Downloading Pesto",
        SetupPhase::Starting => "Starting Pesto",
        SetupPhase::Ready => "Pesto is ready",
        SetupPhase::Failed => "Pesto could not finish setup. Try again.",
    }
}

pub fn step_progress(phase: SetupPhase) -> u8 {
    match phase {
        SetupPhase::Idle | SetupPhase::Checking => 5,
        SetupPhase::NeedsSetup => 0,
        SetupPhase::GettingReady => 25,
        SetupPhase::NeedsRestart => 40,
        SetupPhase::Downloading => 60,
        SetupPhase::Starting => 85,
        SetupPhase::Ready => 100,
        SetupPhase::Failed => 0,
    }
}

pub fn view_for(phase: SetupPhase) -> SetupView {
    SetupView {
        phase,
        sentence: step_sentence(phase).into(),
        progress: step_progress(phase),
        show_setup: matches!(phase, SetupPhase::NeedsSetup | SetupPhase::Failed),
        show_progress: matches!(
            phase,
            SetupPhase::GettingReady
                | SetupPhase::Downloading
                | SetupPhase::Starting
                | SetupPhase::Ready
                | SetupPhase::NeedsRestart
        ),
        can_retry: matches!(phase, SetupPhase::Failed | SetupPhase::NeedsRestart),
    }
}

pub fn phase_from_line(line: &str) -> Option<SetupPhase> {
    let lower = line.trim().to_lowercase();
    if lower.contains("pesto-setup: getting-ready") || lower.contains("getting things ready") {
        return Some(SetupPhase::GettingReady);
    }
    if lower.contains("pesto-setup: downloading") || lower.starts_with("pulling ") {
        return Some(SetupPhase::Downloading);
    }
    if lower.contains("pesto-setup: starting") || lower.starts_with("starting the host") {
        return Some(SetupPhase::Starting);
    }
    if lower.contains("pesto-setup: ready") || lower.contains("host is ready") {
        return Some(SetupPhase::Ready);
    }
    if lower.contains("needs a restart") || lower.contains("restart this computer") {
        return Some(SetupPhase::NeedsRestart);
    }
    None
}

pub fn friendly_error(text: &str) -> String {
    let lower = text.to_lowercase();
    if lower.contains("restart") {
        return step_sentence(SetupPhase::NeedsRestart).into();
    }
    if lower.contains("permission")
        || lower.contains("password")
        || lower.contains("denied")
        || lower.contains("approval")
        || lower.contains("uac")
    {
        return "Pesto needs permission to finish setup. Try again and allow the prompt.".into();
    }
    if lower.contains("checksum") {
        return "The download did not look right. Try again.".into();
    }
    if lower.contains("could not reach")
        || lower.contains("network")
        || lower.contains("download failed")
    {
        return "Pesto could not download what it needs. Check the internet connection and try again."
            .into();
    }
    if lower.contains("did not become ready") || lower.contains("could not start") {
        return "Pesto could not start. Try again.".into();
    }
    if lower.contains("windows needs one extra approval") {
        return "Windows needs one extra approval and may ask you to restart. After that, Pesto will continue setup.".into();
    }
    step_sentence(SetupPhase::Failed).into()
}

pub fn user_text_is_plain(text: &str) -> bool {
    let lower = text.to_lowercase();
    !lower.contains("docker")
        && !lower.contains("wsl")
        && !lower.contains("sudo")
        && !lower.contains("apt")
        && !lower.contains("compose")
        && !lower.contains("lk_")
}

pub fn windows_restart_sentence() -> &'static str {
    "Windows needs one extra approval and may ask you to restart. After that, Pesto will continue setup."
}

pub fn later_launch_should_start(runtime_ready: bool, host_ready: bool) -> bool {
    !runtime_ready || !host_ready
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_launch_asks_to_set_up_pesto() {
        let view = view_for(SetupPhase::NeedsSetup);
        assert!(view.show_setup);
        assert!(!view.show_progress);
        assert_eq!(view.sentence, "Pesto is not set up on this computer yet.");
        assert!(user_text_is_plain(&view.sentence));
    }

    #[test]
    fn progress_steps_use_plain_wording() {
        for phase in [
            SetupPhase::GettingReady,
            SetupPhase::Downloading,
            SetupPhase::Starting,
            SetupPhase::Ready,
        ] {
            let view = view_for(phase);
            assert!(view.show_progress);
            assert!(user_text_is_plain(&view.sentence), "{}", view.sentence);
            assert!(!view.sentence.to_lowercase().contains("docker"));
        }
        assert_eq!(
            step_sentence(SetupPhase::GettingReady),
            "Getting things ready"
        );
        assert_eq!(step_sentence(SetupPhase::Downloading), "Downloading Pesto");
        assert_eq!(step_sentence(SetupPhase::Starting), "Starting Pesto");
        assert_eq!(step_sentence(SetupPhase::Ready), "Pesto is ready");
        assert_eq!(step_progress(SetupPhase::Ready), 100);
    }

    #[test]
    fn installer_lines_advance_the_state_machine() {
        assert_eq!(
            phase_from_line("pesto-setup: getting-ready"),
            Some(SetupPhase::GettingReady)
        );
        assert_eq!(
            phase_from_line("pesto-setup: downloading"),
            Some(SetupPhase::Downloading)
        );
        assert_eq!(
            phase_from_line("Starting the host from the pulled image."),
            Some(SetupPhase::Starting)
        );
        assert_eq!(
            phase_from_line("Pesto host is ready on this computer."),
            Some(SetupPhase::Ready)
        );
        assert_eq!(
            phase_from_line("Setup needs a restart. Restart this computer, then open Pesto again."),
            Some(SetupPhase::NeedsRestart)
        );
    }

    #[test]
    fn friendly_errors_never_name_the_runtime() {
        for sample in [
            "Docker is not installed",
            "permission denied docker.sock",
            "checksum mismatch",
            "Could not reach GitHub.",
            "The host did not become ready. Try again.",
            "WSL needs a restart",
        ] {
            let message = friendly_error(sample);
            assert!(user_text_is_plain(&message), "{message}");
        }
        assert_eq!(
            friendly_error("Setup needs a restart. Restart this computer, then open Pesto again."),
            step_sentence(SetupPhase::NeedsRestart)
        );
        assert!(windows_restart_sentence().contains("Windows needs one extra approval"));
        assert!(user_text_is_plain(windows_restart_sentence()));
    }

    #[test]
    fn later_launches_start_quietly_when_something_is_stopped() {
        assert!(later_launch_should_start(false, false));
        assert!(later_launch_should_start(true, false));
        assert!(!later_launch_should_start(true, true));
    }
}
