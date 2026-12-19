// The TaskDeck window: the same four places as the phone app (Home, All jobs, History, Settings), the command
// palette (Ctrl+K), job screens built from each job's fields, and each job's settings screen. The jobs are the
// phone app's Python jobs, run by the job host (job_host.h). Pins, history, drafts and settings are kept in
// state.json (store.h); secret settings in Credential Manager (credentials.h).
#pragma once
#include "commands.h"
#include "imgui.h"
#include "job_host.h"
#include "native_jobs.h"
#include "perf.h"
#include "store.h"
#include "updater.h"

#include <nlohmann/json.hpp>

#include <map>
#include <set>
#include <string>
#include <vector>

struct FieldSpec {
    std::string name, label, kind, help, grouped;
    bool required = false, secret = false, importable = false;
    bool is_private = false;  // kept in drafts but never in run history (a message sent to other devices)
    std::string group;        // fields next to each other with the same group are drawn in one box headed by it
    int lines = 3;
    std::vector<std::string> choices, extensions;
    nlohmann::json def;
};

struct QuickSpec {
    std::string title;
    nlohmann::json inputs;
};

struct JobSpec {
    std::string id, title, description, category, run_label, commit_label, committed_label, search;
    std::string after_commit_job;  // offered as a button once the commit succeeds; it opens and runs
    std::string on_drop;  // files dropped on the job: "" just fill fields; "run" runs it; "commit" also commits
    std::string settings_id;  // whose stored settings it uses (another job's, for jobs that share them)
    std::vector<std::string> tags, settings_actions;
    std::vector<std::pair<std::string, std::string>> accounts;  // account id, the toggle input that turns it on
    std::vector<FieldSpec> fields, settings;
    std::vector<QuickSpec> quick_actions;
};

struct Problem {
    std::string message, fix;  // fix: "settings" offers Open settings, "recheck" only Check again
    bool blocking = true;
};

// A background task a job started (the host's core/tasks.py Task): an upload that goes on after the run.
struct TaskState {
    struct Phase {
        std::string label, unit;  // unit: "bytes" or "files"
        long long done = 0, total = 0;
        double fraction = -1;     // -1: not known
    };
    int id = 0, run = 0;
    std::string job_id, title, status, note, message, fix, retry_label, drive_url;
    std::string open_path;  // a folder to offer "Open folder" for, when done (Extract archive)
    long long done = 0, total = 0;
    double fraction = -1, eta = -1, speed = -1;  // -1: not known yet
    std::vector<Phase> phases;
    nlohmann::json inputs;
    bool in_history = false, cancel_sent = false, confirm_cancel = false;
    bool running() const { return status == "running"; }
};

// The Google account jobs sign in with (Drive): settings id "account:google", as on the phone (ui/accounts.py).
// client_id and email in state.json; client_secret and refresh_token in Credential Manager.
struct GoogleState {
    bool setup_open = false;       // the Set up screen (client ID and secret)
    std::string client_id, client_secret, setup_error;
    bool connecting = false;       // the sign-in window
    int req = 0;
    std::string user_code, url, status, error;
    int retry_task = 0;            // a task to retry once connected ("Connect again")
};

struct RunState {
    int id = 0;
    std::string job_id, job_title;
    nlohmann::json inputs;  // as run, for history
    bool done = false, ok = false, cancelled = false, cancel_sent = false;
    int step = 0, total = 0;
    std::string step_name, error, started;  // started: local time, "14:05:09"
    double began = 0, step_began = 0;        // ImGui::GetTime() when the run and its current step started
    std::string status;                      // what the step is doing (the job's ctx.status), "" when nothing
    double status_fraction = -1;             // how far into the step, or -1 when the job doesn't know
    double seconds = 0;
    nlohmann::json result;  // the host's result object, or null
    // The commit step (two-phase jobs): idle -> committing -> committed, or a message and a confirm button.
    enum class Commit { Idle, Committing, Committed, Failed } commit = Commit::Idle;
    std::string commit_message, confirm_label;
    bool auto_commit = false;  // started by a drop on a job whose on_drop is "commit": commits when it can
};

// Values entered on a form: text for every kind but toggles.
struct FormValues {
    std::map<std::string, std::string> text;
    std::map<std::string, bool> flags;
};

// What's entered on one job's screen. Kept as a draft in state.json until the job is done.
struct JobForm : FormValues {
    std::vector<Problem> problems;
    bool filled = false;    // defaults and the draft put in
    bool checked = false;   // check_ready asked
    bool checking = false;  // waiting for the answer
    bool dirty = false;     // edited since the draft was saved
    int run_id = 0;  // the run shown on the screen (0 = none yet)
};

// One job's settings screen while it's open. Edits are kept as soon as a field is left (or the page is), and
// then checked in the background; nothing waits for a Save.
struct SettingsForm : FormValues {
    std::string job_id;
    std::set<std::string> shown;  // secret fields shown in clear
    nlohmann::json original;      // as the page opened: what Undo changes goes back to
    nlohmann::json saved;         // as last kept
    double check_at = -1;         // when to check what's kept (ImGui time; < 0: nothing to check)
    int check_req = 0;            // the check whose answer counts (older ones are for older values)
    bool checked = false;         // an answer for what's kept now
    std::vector<std::string> passed;
    std::vector<Problem> problems;
    std::vector<std::string> action_text;  // what each settings button found
    std::vector<bool> action_busy;
};

// A job run or background task, as the tray icon's menu and the close notice list it.
struct Activity {
    bool task = false;  // a background task (tasks_), else a run (runs_)
    int id = 0;
    std::string title, status;  // status: "Step 2 of 4: pack", "42%", "Done", "Failed: ..."
    bool running = false, stopping = false;
    bool needs_you = false;  // ended badly (failed), or waits for its commit button
};

class Shell {
public:
    // What closing the window does while something runs: ask (the close notice), keep running in the tray
    // until it's done, or stop it and quit. Kept in state.json ("desktop_close_with_tasks").
    enum class CloseChoice { Ask, Tray, Quit };
    enum class CloseAction { None, Tray, Quit };
    // Opens the state file and starts the job host; messages from it wake `hwnd`'s message loop.
    void start(HWND hwnd);
    // Applies what the job host sent since the last frame. Call before the frame.
    void pump();
    // Draws one frame. Returns true while something animates, so the loop keeps drawing; otherwise the
    // window sleeps until the next input or job host message.
    bool draw(const PerfSnapshot& perf);
    // While a slow animation shows (a running job's throbber), how soon to draw again (ms); 0 = no need.
    int redraw_after_ms() const { return redraw_ms_; }
    // Work that can't happen inside a frame (the file dialog, which runs its own modal loop). Call after Present.
    void after_frame();
    // Saves the open job's draft and stops the job host.
    void stop();
    // Background tasks still running (closing the app stops them), and the first one's title.
    int running_tasks(std::string* first_title = nullptr) const;
    // Runs and background tasks still going, oldest first.
    std::vector<Activity> activities() const;
    // Runs and tasks that ended since the last call (for the tray's notification while the window is closed).
    std::vector<Activity> take_ended();
    void cancel(const Activity& a);
    void cancel_all();
    CloseChoice close_choice() const;
    void set_close_choice(CloseChoice c);
    // Shows the close notice in the window; the answer comes from take_close_action() after a frame.
    void ask_close();
    CloseAction take_close_action();
    // Restart was pressed on an unpacked update: true once, then the app quits, installs it and restarts.
    bool take_restart_for_update();
    // Files dropped on the window from Explorer, at `where` (client pixels, the same as ImGui's coordinates).
    // The open job's file field under the point gets them; anywhere else on the job, its first multi-file field.
    void drop_files(std::vector<std::wstring> paths, ImVec2 where);
    // Files being dragged over the window (OLE drag and drop): the target under `where` lights up. True when
    // the open job takes files at all (the cursor then shows a copy).
    bool drag_over(const std::vector<std::wstring>& paths, ImVec2 where);
    void drag_leave();

private:
    int redraw_ms_ = 0;
    void draw_close_notice();
    void draw_update_banner();
    // The strip along the bottom: TaskDeck's version, and a callout when a newer one is available.
    void draw_status_bar();
    void draw_update_status();
    bool update_checks() const;  // check for updates at start (Settings)
    Activity run_activity(const RunState& run) const;
    void start_host();
    // Sends an op to whichever runs the job: the C++ jobs (native_) or the Python job host.
    void send(const nlohmann::json& msg);
    // The job can run now: a C++ job, or the job host is ready.
    bool job_ready(const JobSpec& job) const;
    void add_native_jobs();
    void draw_home();
    void draw_jobs();
    void draw_history();
    void draw_settings(const PerfSnapshot& perf);
    void draw_palette();
    void draw_job(const JobSpec& job);
    void draw_job_settings(const JobSpec& job);
    // Returns true when the value was edited.
    bool draw_field(const std::string& owner, FormValues& form, const FieldSpec& f, std::set<std::string>* shown);
    void draw_run(const JobSpec& job, RunState& run);
    void draw_host_status();
    void draw_notice();
    void draw_task(TaskState& task, bool on_job_screen);
    void draw_google_rows();
    void draw_google_setup();
    void draw_google_connect();
    void on_task(const nlohmann::json& msg);
    nlohmann::json google_values();
    void google_save(const nlohmann::json& changes);
    void google_connect(int retry_task = 0);
    void send_accounts();
    void tile_menu(const JobSpec& job, int index, int count);

    void go(int tab);
    void open_job(const std::string& id, const nlohmann::json* inputs = nullptr);
    void close_job();
    void open_settings(const std::string& job_id);
    void run_job(const JobSpec& job, JobForm& form);
    void toggle_pin(const std::string& id);
    JobForm& form_for(const JobSpec& job);
    const JobSpec* find_job(const std::string& id) const;
    void on_message(const nlohmann::json& msg);
    void on_reply(const nlohmann::json& msg);
    void save_draft(const std::string& job_id);
    // What a form's inputs are for: running (all of them), a draft (not passwords), History (not passwords,
    // not private fields).
    enum class Keep { Run, Draft, History };
    nlohmann::json form_inputs(const JobSpec& job, const JobForm& form, Keep keep) const;
    // A background task's inputs as History keeps them: without the job's secret and private fields.
    nlohmann::json history_inputs(const std::string& job_id, const nlohmann::json& inputs) const;

    // Settings: what's stored (plain values in state.json, secrets from Credential Manager), and saving.
    const JobSpec& settings_owner(const JobSpec& job) const;  // the job whose settings fields describe them
    nlohmann::json job_settings(const JobSpec& job);
    void save_settings(const JobSpec& job, const nlohmann::json& values);
    const std::map<std::string, std::string>& secrets(const JobSpec& owner);
    void fill_settings_form(const JobSpec& owner, const nlohmann::json& values);
    nlohmann::json settings_form_values() const;
    void keep_settings(bool check_now);  // the settings page's edits: kept, then checked
    void close_settings();

    std::vector<Command> build_commands() const;
    void run_command(const std::string& id);
    std::map<std::string, int> command_usage() const;

    enum class Tab { Home, Jobs, History, Settings } tab_ = Tab::Home;
    HWND hwnd_ = nullptr;
    Store store_;
    JobHost host_;
    NativeJobs native_;
    enum class HostState { Starting, Ready, Failed } host_state_ = HostState::Starting;
    std::string host_error_, python_version_, notice_, credential_error_;
    ImVec4 notice_color_;
    std::map<std::string, std::string> load_errors_;
    std::string missing_packages_;  // what the job host's Python lacks, and the command that installs it
    std::vector<JobSpec> jobs_;
    std::map<std::string, JobForm> forms_;
    std::map<int, RunState> runs_;
    std::map<double, int> session_runs_;  // history entry time -> run id, for runs of this session
    std::map<std::string, std::map<std::string, std::string>> secrets_;  // settings id -> field -> value
    SettingsForm settings_form_;
    std::map<int, TaskState> tasks_;
    GoogleState google_;
    std::vector<Activity> ended_;
    bool close_notice_ = false, close_dont_ask_ = false;
    CloseAction close_action_ = CloseAction::None;
    Updater updater_;
    bool update_banner_hidden_ = false, restart_for_update_ = false;
    bool scroll_to_updates_ = false;  // the status bar's callout opened Settings: show App updates

    // Requests waiting for a reply from the job host.
    struct Request { enum Kind { Check, Test, Action } kind; std::string job_id; int index = 0; bool save = false; };
    std::map<int, Request> requests_;
    int next_id_ = 1;

    std::string open_job_id_, settings_job_id_;
    bool palette_open_ = false, palette_focus_ = false, show_demo_ = false;
    std::string palette_query_;
    int palette_selected_ = 0;

    // File dialogs to show after the frame: Browse/Add for a job field, Import file for a setting.
    struct Browse { std::string job_id, field; bool multiple = false, settings = false, import = false; std::vector<std::string> extensions; bool folder = false; };
    std::vector<Browse> browse_;

    // Files dropped on the window, until the next frame's job screen takes them.
    struct Drop { std::vector<std::wstring> paths; ImVec2 where; bool taken = false; };
    std::vector<Drop> drops_;
    // Files being dragged over the window: how many, and where (client pixels).
    struct Drag { bool active = false; int count = 0; ImVec2 at; } drag_;
    bool dragging_over(ImVec2 min, ImVec2 max) const {
        return drag_.active && drag_.at.x >= min.x && drag_.at.x < max.x && drag_.at.y >= min.y && drag_.at.y < max.y;
    }
    // A drop on a job with on_drop: run it (and commit when it can) once its form has taken the files.
    std::string run_after_drop_;
    // Drawing a field group's box: fields keep this much room free on the right, for the box's frame.
    float right_inset_ = 0;
    float inline_label_w_ = 0;
    bool in_box_ = false;        // drawing a box's fields (Field.group)
    std::string hot_row_;        // the label of the box's row one dragged file is over
    bool box_took_drop_ = false; // files dropped this frame went into a box (its rows or its own field)  // > 0: a field in a box shows its label to the left of its input, this wide
    void draw_fields(const JobSpec& job, JobForm& form);
    // Puts dropped files into a file field: replaces a single-file field's value, adds to a multi-file one.
    // Files with another extension than the field takes are left out, and said so.
    void take_drop(Drop& d, const std::string& job_id, const FieldSpec& f);
    // After a commit: the job its button opens (after the frame), then runs once its checks pass.
    std::string open_after_commit_, run_when_ready_;
};
