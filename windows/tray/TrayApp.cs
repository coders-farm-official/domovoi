// The notification-area icon and its menu.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace Domovoi.Windows.Tray
{
    public sealed class TrayApp : ApplicationContext
    {
        readonly Options opt;
        readonly ITrayStore store;
        readonly Log log;
        readonly string exe;
        readonly NotifyIcon icon = new NotifyIcon();
        readonly ContextMenuStrip menu = new ContextMenuStrip();
        readonly System.Windows.Forms.Timer poll = new System.Windows.Forms.Timer();
        readonly Control ui = new Control();
        readonly Probe probe;
        // "Open on the Domovoi PC" for the media folders (MediaOpen.cs),
        // asked with each status poll.
        readonly IMediaServer media;
        readonly ReadyClock clock = new ReadyClock();
        readonly Notifier notifier = new Notifier();
        readonly SeenTwice intruder = new SeenTwice();
        // wsl.exe's version when Domovoi was last up (Status.WslVerdict).
        string wslVersionWhenUp;
        Verdict verdict = new Verdict { State = TrayState.Starting, Line = "Domovoi: checking..." };
        TrayState? shownState;
        bool shownAttention;
        Icon current;
        int probing;
        CardWizard wizard;

        // The Windows update (Updater.cs).
        readonly System.Windows.Forms.Timer updatePoll = new System.Windows.Forms.Timer();
        readonly HttpUpdateServer updates;
        readonly string updatesRoot;
        // A request from another device stays in sight until it is handled
        // (Reminder.cs): the icon's attention state, the notification again
        // with a back-off, a click on the icon itself.
        readonly RequestReminder reminder = new RequestReminder();
        readonly System.Windows.Forms.Timer remindTick = new System.Windows.Forms.Timer();
        readonly System.Windows.Forms.Timer clickWait = new System.Windows.Forms.Timer();
        bool attention;
        // The state that showed the waiting request (a poll that got no
        // answer leaves updateState null; a click still has this).
        UpdateState waitingState;
        UpdateState updateState;
        string seenRequest;
        bool stepRunning;
        int updating;
        Action balloonAction;

        public TrayApp(Options opt, ITrayStore store, Log log, string exe)
        {
            this.opt = opt;
            this.store = store;
            this.log = log;
            this.exe = exe;
            ui.CreateControl();
            HouseDoor.Log = log.Write;
            probe = new Probe(opt.Service, opt.WebUrl, opt.CoreUrl);
            media = new HttpMediaServer(opt.CoreUrl);
            menu.Opening += delegate { Build(menu.Items, verdict, Addresses.Pick(Addresses.FromWindows()), Awake.CurrentSignedOutLine()); };
            menu.Items.Add("...");
            icon.ContextMenuStrip = menu;
            icon.MouseDoubleClick += delegate (object s, MouseEventArgs e)
            {
                if (e.Button != MouseButtons.Left) return;
                clickWait.Stop();
                OpenDomovoi(opt.WebUrl + "/");
            };
            // While a request waits, a single click on the icon starts the
            // step; it waits out the double-click time first, so a
            // double-click still only opens Domovoi.
            icon.MouseClick += delegate (object s, MouseEventArgs e)
            {
                if (e.Button == MouseButtons.Left && attention && !stepRunning) { clickWait.Stop(); clickWait.Start(); }
            };
            clickWait.Interval = Math.Max(200, SystemInformation.DoubleClickTime);
            clickWait.Tick += delegate
            {
                clickWait.Stop();
                UpdateState st = updateState ?? waitingState;
                if (!attention || stepRunning || st == null || st.RequestId == null) return;
                log.Write("update: the icon was clicked; starting the Windows step");
                StartWindowsStep(st, false, true);
            };
            ShowState();
            icon.Visible = true;
            if (Startup.KeepAwake(store)) Awake.Hold(true);
            poll.Interval = 5000;
            poll.Tick += delegate { Poll(); };
            poll.Start();
            Poll();
            updates = new HttpUpdateServer(opt.CoreUrl);
            updatesRoot = UpdateRun.Root(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData));
            // A developer run keeps its runs apart from the real tray's.
            if (opt.Dev) updatesRoot = updatesRoot + "-dev-" + opt.Profile;
            icon.BalloonTipClicked += delegate { Action a = balloonAction; balloonAction = null; if (a != null) a(); };
            icon.BalloonTipClosed += delegate { balloonAction = null; };
            updatePoll.Interval = 30000;
            updatePoll.Tick += delegate { PollUpdates(); };
            if (!Program.Snapshotting)
            {
                PendingRun keep = PendingRun.Load(updatesRoot);
                UpdateRun.Prune(updatesRoot, DateTime.UtcNow, keep != null ? keep.Run : null);
                updatePoll.Start();
                PollUpdates();
                remindTick.Interval = 15000;
                remindTick.Tick += delegate { reminder.Observe(IdleTime()); Remind(); };
                remindTick.Start();
                Microsoft.Win32.SystemEvents.SessionSwitch += OnSessionSwitch;
            }
            log.Write("tray started (" + (opt.Dev ? "developer profile " + opt.Profile + ", " + opt.WebUrl : "installed Domovoi") + ")");
        }

        // -- status -----------------------------------------------------

        void Poll()
        {
            if (Interlocked.Exchange(ref probing, 1) == 1) return;
            ThreadPool.QueueUserWorkItem(delegate
            {
                Facts f;
                try { f = probe.Gather(); }
                catch (Exception e) { f = new Facts(); log.Write("probe failed: " + e.Message); }
                if (f.CoreReachable && !Program.Snapshotting)
                {
                    try { MediaOpen.Run(media, MediaOpen.Here(log.Write)); }
                    catch (Exception e) { log.Write("opening a media folder failed: " + e.Message); }
                }
                try { ui.BeginInvoke(new Action(delegate { Apply(f); })); }
                catch (InvalidOperationException) { }
                finally { Interlocked.Exchange(ref probing, 0); }
            });
        }

        void Apply(Facts f)
        {
            DateTime now = DateTime.UtcNow;
            f.WslVersionWhenUp = wslVersionWhenUp;
            f.Intruder = intruder.Confirm(f.Intruder);
            Verdict v = Status.Decide(f, clock.Since(f, now), now, opt.Grace);
            if (v.Up) wslVersionWhenUp = WslOutage.ExeVersion(Paths.WslExe) ?? wslVersionWhenUp;
            if (v.Line != verdict.Line) log.Write(v.Line + (v.Detail != null ? " (" + v.Detail + ")" : ""));
            verdict = v;
            ShowState();
            string[] note = notifier.Next(v);
            if (note != null && icon.Visible)
                icon.ShowBalloonTip(8000, note[0], note[1], v.Up ? ToolTipIcon.Info : ToolTipIcon.Warning);
            else NoteSetup(f.Setup);
        }

        // A Setup that didn't finish: one notification per failure (this
        // account remembers which it showed), then the menu's second line.
        public const string SetupNoticePref = "SetupFailureShown";

        void NoteSetup(SetupOutcome s)
        {
            string[] words = s != null ? s.Notification() : null;
            if (words == null || !icon.Visible || Program.Snapshotting) return;
            int id = s.NoticeId();
            if (store.Dword(SetupNoticePref) == id) return;
            store.SetDword(SetupNoticePref, id);
            log.Write("the last Setup didn't finish: " + words[1]);
            icon.ShowBalloonTip(30000, words[0], words[1], ToolTipIcon.Warning);
        }

        void ShowState()
        {
            if (shownState != verdict.State || shownAttention != attention)
            {
                Icon old = current;
                current = Icons.Make(verdict.State, SystemInformation.SmallIconSize.Width, attention);
                icon.Icon = current;
                if (old != null) old.Dispose();
                shownState = verdict.State;
                shownAttention = attention;
            }
            string tip = attention ? ReminderWords.Tip : verdict.Line;
            icon.Text = tip.Length > 63 ? tip.Substring(0, 63) : tip;
        }

        // -- the menu ---------------------------------------------------

        // The menu for a verdict (also used by --snapshot).
        public void Build(ToolStripItemCollection items, Verdict v, List<LanAddress> lan, string awakeLine)
        {
            items.Clear();
            var head = new ToolStripMenuItem(v.Line) { Enabled = true, Image = Icons.Picture(v.State, 16) };
            head.Font = new Font(menu.Font, FontStyle.Bold);
            head.Click += delegate { OpenDomovoi(opt.WebUrl + "/"); };
            items.Add(head);
            if (v.Detail != null) items.Add(new ToolStripMenuItem(v.Detail) { Enabled = false });
            items.Add(new ToolStripSeparator());

            var open = new ToolStripMenuItem("Open Domovoi");
            open.Font = new Font(menu.Font, FontStyle.Bold);
            open.Click += delegate { OpenDomovoi(opt.WebUrl + "/"); };
            items.Add(open);
            AddressItems(items, lan);
            var manual = new ToolStripMenuItem("User manual");
            manual.Click += delegate { OpenDomovoi(ManualUrl(opt.WebUrl)); };
            items.Add(manual);
            items.Add(new ToolStripSeparator());

            var card = new ToolStripMenuItem("Prepare a room's SD card...");
            card.Click += delegate { OpenCardHelper(); };
            items.Add(card);
            items.Add(new ToolStripSeparator());

            var awake = new ToolStripMenuItem("Keep this PC awake") { Checked = Startup.KeepAwake(store), CheckOnClick = false };
            awake.Click += delegate
            {
                bool on = !Startup.KeepAwake(store);
                store.SetDword(Startup.AwakePref, on ? 1 : 0);
                Awake.Hold(on);
                log.Write("keep this PC awake: " + (on ? "on" : "off"));
            };
            items.Add(awake);
            if (awakeLine != null) items.Add(new ToolStripMenuItem(awakeLine) { Enabled = false });
            var start = new ToolStripMenuItem("Start with Windows") { Checked = Startup.StartWithWindows(store) };
            start.Click += delegate
            {
                bool on = !Startup.StartWithWindows(store);
                Startup.SetStartWithWindows(store, exe, on, File.Exists);
                log.Write("start with Windows: " + (on ? "on" : "off"));
            };
            items.Add(start);
            MemoryItems(items, ReadMemory(Path.Combine(Paths.HostOut, MemoryShare.TrayFile)));
            items.Add(new ToolStripSeparator());

            var logs = new ToolStripMenuItem("Save logs for support...");
            logs.Click += delegate { SaveLogs(); };
            items.Add(logs);
            bool finish = updateState != null && updateState.RequestId != null && WindowsStep.WindowsNeeded(updateState, BuildVersion.Version);
            var update = new ToolStripMenuItem(stepRunning ? "Updating Domovoi..." : finish ? "Finish updating Domovoi..." : "Update Domovoi...")
            {
                Enabled = opt.Service != null && !stepRunning,
            };
            if (finish && !stepRunning) update.Font = new Font(menu.Font, FontStyle.Bold);
            UpdateState asOf = updateState;
            update.Click += delegate { if (finish) StartWindowsStep(asOf, false, true); else UpdateFromMenu(); };
            items.Add(update);
            var restart = new ToolStripMenuItem("Restart Domovoi...") { Enabled = opt.Service != null };
            restart.Click += delegate { Restart(); };
            items.Add(restart);
            var reset = new ToolStripMenuItem("Reset the admin password...") { Enabled = opt.Service != null && !resetRunning };
            reset.Click += delegate { ResetAdminPassword(); };
            items.Add(reset);
            items.Add(new ToolStripSeparator());
            var hide = new ToolStripMenuItem("Hide this icon");
            hide.Click += delegate { Hide(); };
            items.Add(hide);
        }

        // "Memory: using A of B GB - change" (MemoryShare.cs), from what
        // DomovoiHost reports in host\out\memory.json; nothing when it
        // doesn't (no install on this PC, or a DomovoiHost from before 1.6.0).
        void MemoryItems(ToolStripItemCollection items, MemoryReport r)
        {
            DateTime now = DateTime.UtcNow;
            string line = MemoryShare.TrayLine(r, now);
            if (line == null) return;
            var mem = new ToolStripMenuItem(line) { Enabled = opt.Service != null && !memoryRunning };
            mem.Click += delegate { ChangeMemory(r); };
            items.Add(mem);
            string again = MemoryShare.RestartLine(r, now);
            if (again != null) items.Add(new ToolStripMenuItem(again) { Enabled = false });
        }

        // host\out\memory.json, or null: none, one this account can't
        // read, or not one.
        public static MemoryReport ReadMemory(string path)
        {
            try
            {
                var fi = new FileInfo(path);
                if (!fi.Exists || fi.Length > MemoryShare.MaxReportBytes) return null;
                return MemoryReport.FromJson(Json.ParseObject(File.ReadAllText(fi.FullName, Encoding.UTF8)));
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
            catch (FormatException) { return null; }
            catch (ArgumentException) { return null; }
        }

        bool memoryRunning;

        // The slider, then (only when the person asked for it and said yes
        // again) the restart, through Setup's helper elevated: the tray
        // can't write the hidden account's .wslconfig, and it never runs
        // wsl.exe --shutdown, which would stop every WSL distro of this
        // account. DomovoiHost restarts Domovoi's own Linux system.
        void ChangeMemory(MemoryReport r)
        {
            string helper = Admin.Helper();
            if (helper == null)
            {
                MessageBox.Show("Setup's helper, which changes Domovoi's memory limit, isn't on this PC. Run Domovoi Setup again to repair it, or set the limit in the dashboard: Settings > System > Health > This PC.",
                    "Domovoi's memory", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }
            int gb;
            bool restart;
            using (var f = new MemoryForm(r, DateTime.UtcNow))
            {
                if (f.ShowDialog() != DialogResult.OK) return;
                gb = f.PickedGb;
                restart = f.RestartAsked;
            }
            if (restart && MessageBox.Show("Rooms, phones and the dashboard lose Domovoi for a couple of minutes while it starts again with up to " + Inv.S(gb)
                    + " GB. Windows asks for an administrator's permission next.\n\nShould Domovoi restart now?",
                    "Restart Domovoi", MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
                restart = false;
            if (!restart && gb == r.CapGb) return;
            string args = Admin.MemoryArguments(gb, restart);
            log.Write("memory limit: asked for " + Inv.S(gb) + " GB" + (restart ? " and a restart" : ""));
            memoryRunning = true;
            ThreadPool.QueueUserWorkItem(delegate
            {
                int code;
                string why = Admin.RunElevated(helper, args, 3 * 60 * 1000, out code);
                log.Write("memory limit: " + (why ?? "exit " + Inv.S(code)));
                ui.BeginInvoke(new Action(delegate
                {
                    memoryRunning = false;
                    string[] words = MemoryOutcome(why, code, gb, restart);
                    if (words != null)
                    {
                        if (words[2] == "info") { if (icon.Visible) icon.ShowBalloonTip(6000, words[0], words[1], ToolTipIcon.Info); }
                        else MessageBox.Show(words[1], words[0], MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    }
                    Poll();
                }));
            });
        }

        // What the tray says after the helper ran: title, text, and "info"
        // (a notification) or "warn" (a message box); null: nothing (the
        // person said no to Windows' prompt).
        public static string[] MemoryOutcome(string why, int code, int gb, bool restart)
        {
            string limit = "Domovoi may now use up to " + Inv.S(gb) + " GB.";
            if (why == "cancelled") return null;
            if (why != null) return new[] { "Domovoi's memory", "The limit wasn't changed: " + why + ".", "warn" };
            if (code == MemoryShare.ExitSaved)
                return restart
                    ? new[] { "Domovoi is restarting", limit + " It's back in a couple of minutes.", "info" }
                    : new[] { "Domovoi's memory", limit + " It applies when Domovoi's Linux system next starts: when Windows restarts, or when you restart Domovoi.", "info" };
            if (code == MemoryShare.ExitRestartWaits)
                return new[] { "Domovoi's memory", limit + " It didn't restart: an update or restart of Domovoi is running. Restart it from this menu once that has finished, or it applies when Windows restarts.", "warn" };
            if (code == MemoryShare.ExitNotRunning)
                return new[] { "Domovoi's memory", limit + " Domovoi isn't running now, so it starts with the new limit.", "info" };
            return new[] { "Domovoi's memory", "The limit wasn't changed (code " + Inv.S(code) + "). Save logs for support says why.", "warn" };
        }

        void AddressItems(ToolStripItemCollection items, List<LanAddress> lan)
        {
            if (lan.Count == 0)
            {
                items.Add(new ToolStripMenuItem("Open on this network (no network found)") { Enabled = false });
                return;
            }
            string[] names = { "Open on this network", "Copy address", "Show a code for your phone" };
            Action<string>[] acts = { delegate (string u) { OpenDomovoi(u + "/"); }, CopyAddress, ShowCode };
            for (int i = 0; i < names.Length; i++)
            {
                Action<string> act = acts[i];
                if (lan.Count == 1)
                {
                    string url = Addresses.Url(opt.WebUrl, lan[0].Address);
                    var item = new ToolStripMenuItem(i == 0 ? names[i] + " (" + lan[0].Address + ")" : names[i]);
                    item.Click += delegate { act(url); };
                    items.Add(item);
                }
                else
                {
                    var parent = new ToolStripMenuItem(names[i]);
                    foreach (LanAddress a in lan)
                    {
                        string url = Addresses.Url(opt.WebUrl, a.Address);
                        var sub = new ToolStripMenuItem(a.Address + "  (" + a.Adapter + ")");
                        sub.Click += delegate { act(url); };
                        parent.DropDownItems.Add(sub);
                    }
                    items.Add(parent);
                }
            }
            // The network name DomovoiHost holds (MdnsResponder.cs), for a
            // browser. "Copy address" and the phone code keep the address: a
            // phone saves the server it pairs with, and a name is no proof.
            string fqdn = Addresses.NetworkName();
            if (fqdn != null)
            {
                string named = Addresses.NameUrl(opt.WebUrl, fqdn);
                var byName = new ToolStripMenuItem("Open as " + fqdn);
                byName.Click += delegate { OpenDomovoi(named + "/"); };
                items.Add(byName);
            }
        }

        // -- actions ----------------------------------------------------

        // The dashboard's user manual (its #manual page), on the same
        // dashboard "Open Domovoi" opens.
        public static string ManualUrl(string webUrl) { return webUrl.TrimEnd('/') + "/#manual"; }

        // The dashboard in the browser, where a person types the admin
        // password: not while another program holds its port.
        void OpenDomovoi(string url)
        {
            Uri u;
            if (Uri.TryCreate(url, UriKind.Absolute, out u) && HouseDoor.SomeoneElse(u.Port))
            {
                log.Write("not opening " + url + ": another program on this PC holds port " + Inv.S(u.Port));
                MessageBox.Show(NetworkMode.WrongNow() ? NetworkMode.Problem + ", so the page wasn't opened. " + NetworkMode.WhatToDo
                    : "Another program on this PC is answering in Domovoi's place, so the page wasn't opened. Restart this PC, then try again.",
                    "Domovoi", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            OpenUrl(url);
        }

        public static void OpenUrl(string url)
        {
            Uri u;
            if (!Uri.TryCreate(url, UriKind.Absolute, out u) || (u.Scheme != "http" && u.Scheme != "https")) return;
            try { Process.Start(new ProcessStartInfo(u.AbsoluteUri) { UseShellExecute = true }); }
            catch (System.ComponentModel.Win32Exception) { }
        }

        void CopyAddress(string url)
        {
            try
            {
                Clipboard.SetText(url);
                if (icon.Visible) icon.ShowBalloonTip(4000, "Address copied", url, ToolTipIcon.Info);
            }
            catch (ExternalException) { }
        }

        void ShowCode(string url)
        {
            var f = new QrForm(url);
            f.FormClosed += delegate { f.Dispose(); };
            f.Show();
            f.Activate();
        }

        public void OpenCardHelper()
        {
            if (wizard != null && !wizard.IsDisposed) { wizard.WindowState = FormWindowState.Normal; wizard.Activate(); return; }
            string web = opt.WebUrl;
            wizard = new CardWizard(web, new WindowsDrives(opt.FakeCards, !opt.Dev), opt.Downloads ?? Folders.Downloads(), OpenDomovoi,
                delegate { return Probe.ServerIdentity(web); });
            wizard.FormClosed += delegate { wizard.Dispose(); wizard = null; };
            wizard.Show();
            wizard.Activate();
        }

        bool resetRunning;

        // Windows asks for an administrator first; the helper does the rest,
        // in its own windows (helper\AdminResetStep.cs).
        void ResetAdminPassword()
        {
            string helper = Admin.Helper();
            if (helper == null)
            {
                MessageBox.Show("Setup's helper, which resets the password, isn't on this PC. Run Domovoi Setup again to repair it.",
                    "Reset the admin password", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }
            log.Write("password reset asked for");
            resetRunning = true;
            ThreadPool.QueueUserWorkItem(delegate
            {
                int code;
                // The code's window stays until the person closes it.
                string why = Admin.RunElevated(helper, Admin.ResetAdminArguments, 30 * 60 * 1000, out code);
                log.Write("password reset: " + (why ?? "exit " + Inv.S(code)));
                ui.BeginInvoke(new Action(delegate
                {
                    resetRunning = false;
                    string words = ResetOutcome(why, code);
                    if (words != null) MessageBox.Show(words, "Reset the admin password", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                }));
            });
        }

        // What the tray itself says after the helper ran; null: nothing (the
        // person said no, or the helper's own window said it).
        public static string ResetOutcome(string why, int exitCode)
        {
            if (why == null) return exitCode == 2 ? AdminReset.UpdateFirst : null;
            if (why == "cancelled" || why == "it is still running") return null;
            return "The password reset didn't start: " + why + ".";
        }

        void Restart()
        {
            if (MessageBox.Show("Restart Domovoi?\n\nRooms, phones and the dashboard lose Domovoi for a minute or two while it starts again. Windows asks for an administrator's permission next.",
                    "Restart Domovoi", MessageBoxButtons.OKCancel, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.OK)
                return;
            string args = Admin.RestartArguments(opt.Service);
            log.Write("restart asked for (" + opt.Service + ")");
            ThreadPool.QueueUserWorkItem(delegate
            {
                string why = Admin.RunElevated(Admin.PowerShell, args, 5 * 60 * 1000);
                log.Write("restart: " + (why ?? "done"));
                ui.BeginInvoke(new Action(delegate
                {
                    if (why == null) { if (icon.Visible) icon.ShowBalloonTip(5000, "Domovoi is restarting", "It's back in a minute or two.", ToolTipIcon.Info); }
                    else if (why != "cancelled") MessageBox.Show("Domovoi didn't restart: " + why + ".", "Restart Domovoi", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    Poll();
                }));
            });
        }

        // -- the Windows update (Updater.cs) ------------------------------

        void PollUpdates()
        {
            if (Interlocked.Exchange(ref updating, 1) == 1) return;
            bool running = stepRunning;
            string seen = seenRequest;
            ThreadPool.QueueUserWorkItem(delegate
            {
                UpdateState st = null;
                PendingDone done = null;
                UpdateAction act = UpdateAction.Nothing;
                try
                {
                    // An earlier run's outcome first, then the state: never
                    // a decision on a state read before that outcome landed.
                    act = UpdatePoll.Run(updates, updatesRoot, UpdateRun.AdminRoot, DateTime.UtcNow, seen, running, BuildVersion.Version, out st, out done);
                }
                catch (Exception e) { log.Write("update poll failed: " + e.Message); }
                finally { Interlocked.Exchange(ref updating, 0); }
                Invoke(delegate { OnUpdateState(st, act, done); });
            });
        }

        void OnUpdateState(UpdateState st, UpdateAction act, PendingDone done)
        {
            updateState = st;
            // No answer (the core restarting, say) changes nothing: the
            // reminder keeps what it knew until the core says otherwise.
            if (st != null)
            {
                string waiting = RequestReminder.Waiting(st, stepRunning, PendingRun.Load(updatesRoot) != null, BuildVersion.Version);
                if (waiting != null) waitingState = st;
                TrackRequest(waiting);
            }
            if (done != null && done.Show)
            {
                log.Write("update (finished while the icon was away): " + done.Result.Outcome + (done.Result.Detail != null ? " (" + done.Result.Detail + ")" : ""));
                if (icon.Visible)
                    icon.ShowBalloonTip(15000, done.Result.Ok ? "Domovoi is up to date" : "Domovoi's update didn't finish",
                        WindowsStep.Words(done.Result, done.AfterLinux), done.Result.Ok ? ToolTipIcon.Info : ToolTipIcon.Warning);
            }
            if (act == UpdateAction.Nothing || stepRunning || st == null || st.RequestId == seenRequest) return;
            seenRequest = st.RequestId;
            log.Write("the dashboard asked for the Windows step (" + (st.RequestOnThisPc ? "on this PC" : "from another device") + ", " + st.TargetTag + ")"
                + (act == UpdateAction.AlreadyCurrent ? "; this PC already has " + BuildVersion.Version + ", so it is answered without a download" : ""));
            if (act == UpdateAction.StartNow || act == UpdateAction.AlreadyCurrent) { StartWindowsStep(st, false, false); return; }
            // UpdateAction.Notify: the reminder (TrackRequest, Remind) shows it.
            Remind();
        }

        // What waits for a click here now (RequestReminder.Waiting), or null.
        void TrackRequest(string waiting)
        {
            int shown = reminder.Shown;
            string change = reminder.Track(waiting);
            if (change == null) return;
            if (change == "started")
            {
                log.Write("update: request " + waiting + " waits for someone at this PC; the icon shows it until it is handled");
                attention = true;
                // Tell the core at once (the next poll carries it too): the
                // card says the icon on the PC has seen it.
                updates.Noticed = waiting;
                ShowState();
                PollUpdates();
            }
            else
            {
                log.Write("update: the request no longer waits here (started, claimed, withdrawn, answered or not needed); "
                    + shown + " notification" + (shown == 1 ? "" : "s") + " shown");
                attention = false;
                waitingState = null;
                updates.Noticed = null;
                balloonAction = null;
                clickWait.Stop();
                ShowState();
            }
        }

        // The notification, when the reminder says one is due.
        void Remind()
        {
            if (!attention || stepRunning) return;
            string why = reminder.Due(DateTime.UtcNow, IdleTime());
            if (why == null) return;
            UpdateState st = updateState ?? waitingState;
            if (!icon.Visible) { icon.Visible = true; log.Write("update: the hidden icon is back while a request waits"); }
            balloonAction = delegate { StartWindowsStep(updateState ?? waitingState ?? st, false, true); };
            icon.ShowBalloonTip(30000, ReminderWords.Title, ReminderWords.Text(st), ToolTipIcon.Info);
            reminder.Mark(DateTime.UtcNow);
            log.Write("update: notification " + reminder.Shown + " for request " + reminder.RequestId + " ("
                + (why == "first" ? "first" : why == "back" ? "someone is back at the PC" : "still waiting") + ")");
        }

        void OnSessionSwitch(object sender, Microsoft.Win32.SessionSwitchEventArgs e)
        {
            if (e.Reason != Microsoft.Win32.SessionSwitchReason.SessionUnlock) return;
            Invoke(delegate { reminder.Unlocked(); Remind(); });
        }

        [StructLayout(LayoutKind.Sequential)]
        struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }

        [DllImport("user32.dll")]
        static extern bool GetLastInputInfo(ref LASTINPUTINFO plii);

        // Since this session's last keyboard or mouse input (zero when
        // Windows can't say: then someone counts as here).
        static TimeSpan IdleTime()
        {
            var i = new LASTINPUTINFO { cbSize = (uint)Marshal.SizeOf(typeof(LASTINPUTINFO)) };
            if (!GetLastInputInfo(ref i)) return TimeSpan.Zero;
            uint ms = unchecked((uint)Environment.TickCount - i.dwTime);
            return TimeSpan.FromMilliseconds(ms);
        }

        void UpdateFromMenu()
        {
            if (MessageBox.Show("Update Domovoi?\n\nDomovoi checks for updates and installs them: the Linux part first (a backup, then a restart: rooms, phones and the dashboard lose Domovoi for a minute or two), then the Windows part when a newer one is out, which this icon downloads and checks against Domovoi's release key first.\n\nWindows asks for an administrator's permission next.",
                    "Update Domovoi", MessageBoxButtons.OKCancel, MessageBoxIcon.Question, MessageBoxDefaultButton.Button1) != DialogResult.OK)
                return;
            StartWindowsStep(updateState, true, true);
        }

        StepEnv Env()
        {
            return new StepEnv
            {
                Files = new GitHubReleaseFiles(),
                Elevator = new ShellElevator(),
                Key = ReleaseKey.Pinned(),
                Installed = BuildVersion.Version,
                Helper = Admin.Helper(),
                UpdatesRoot = updatesRoot,
                Dev = opt.Dev,
            };
        }

        // linuxFirst: the menu's "Update Domovoi" (both halves); false: a
        // dashboard request (claimed first: one tray only). asked: someone
        // here clicked, so a problem gets a message box rather than a
        // notification.
        // afterLinuxPart: the Windows part of a menu run whose Linux part
        // just updated (UpdateDecision.WindowsAfterLinux).
        void StartWindowsStep(UpdateState known, bool linuxFirst, bool asked, bool afterLinuxPart = false)
        {
            if (stepRunning) return;
            stepRunning = true;
            // Started: the request no longer waits for a click here.
            if (attention) TrackRequest(null);
            string requestId = linuxFirst ? null : (known != null ? known.RequestId : null);
            bool afterLinux = afterLinuxPart || (!linuxFirst && known != null && known.RequestAfterLinux);
            log.Write("update: " + (linuxFirst ? "both halves, from the menu" : afterLinuxPart ? "the Windows step, after the Linux part" : "the Windows step"));
            ThreadPool.QueueUserWorkItem(delegate
            {
                StepResult r;
                string runDir = null, claim = null;
                try
                {
                    if (requestId != null)
                    {
                        claim = updates.Claim(requestId);
                        if (claim == null)
                        {
                            log.Write("update: request " + requestId + " is another tray's, or gone; leaving it");
                            Invoke(delegate
                            {
                                stepRunning = false;
                                if (asked) MessageBox.Show("Another signed-in account's Domovoi icon is already updating Domovoi (or the dashboard withdrew the request).", "Update Domovoi", MessageBoxButtons.OK, MessageBoxIcon.Information);
                            });
                            return;
                        }
                    }
                    UpdateState st = updates.State() ?? known;
                    r = WindowsStep.Start(Env(), st, linuxFirst, out runDir);
                }
                catch (Exception e)
                {
                    if (!(e is IOException || e is UnauthorizedAccessException || e is InvalidOperationException || e is ArgumentException || e is System.Security.Cryptography.CryptographicException)) throw;
                    r = new StepResult { Outcome = Outcome.Failed, Detail = "The update couldn't start: " + e.Message };
                }
                if (!r.Launched)
                {
                    Done(r, r.Kind, requestId, claim, afterLinux, asked);
                    return;
                }
                bool setup = r.Kind == "setup";
                var pending = new PendingRun
                {
                    Run = r.Run, RequestId = requestId, Claim = claim, Kind = r.Kind, AfterLinux = afterLinux,
                    Started = DateTime.UtcNow.ToString("o", System.Globalization.CultureInfo.InvariantCulture), Version = r.Version,
                };
                pending.Save(updatesRoot);
                log.Write("update: " + (setup ? "the helper checks and starts Setup " + r.Version : "the Linux part runs") + " (" + runDir + ")");
                Invoke(delegate
                {
                    if (icon.Visible)
                        icon.ShowBalloonTip(15000, "Updating Domovoi", setup
                            ? "Setup updates the Windows side now. This icon goes away while it does, and comes back when it's done."
                            : "The Linux part is updating. Domovoi is back in a few minutes.", ToolTipIcon.Info);
                });
                int code;
                try { code = r.Process.WaitForExit(); }
                catch (InvalidOperationException) { code = -1; }
                finally { if (r.Held != null) r.Held.Dispose(); }
                // The helper has handed over to Setup, which ends this icon to
                // replace its file: until then (or a refusal), its result.
                StepResult fin = WindowsStep.Finish(UpdateRun.AdminRoot, r.Run, code, r.Kind, r.Version);
                DateTime until = DateTime.UtcNow.AddHours(3);
                while (fin == null && DateTime.UtcNow < until)
                {
                    Thread.Sleep(3000);
                    fin = WindowsStep.Finish(UpdateRun.AdminRoot, r.Run, code, r.Kind, r.Version);
                }
                if (fin == null) fin = new StepResult { Outcome = Outcome.RepairFailed, Detail = "Setup ended without saying how it went.", Log = r.Log };
                pending.Outcome = fin.Outcome; pending.Detail = fin.Detail; pending.Log = fin.Log; pending.Version = fin.Version ?? pending.Version;
                pending.Save(updatesRoot);
                Done(fin, r.Kind, requestId, claim, afterLinux, asked);
            });
        }

        // An outcome: reported to the core (with the claim and what ran),
        // said here, and the run forgotten once the core has it. After the
        // menu run's Linux part alone, the Windows part when the code it
        // pulled now needs one (UpdateDecision.WindowsAfterLinux).
        void Done(StepResult r, string kind, string requestId, string claim, bool afterLinux, bool asked)
        {
            log.Write("update: " + r.Outcome + (r.Detail != null ? " (" + r.Detail + ")" : "") + (r.Log != null ? " log " + r.Log : ""));
            bool reported = updates.Report(requestId, claim, r.Outcome, r.Detail, r.Log, r.Version, ReportKind.Of(kind), afterLinux);
            PendingRun p = PendingRun.Load(updatesRoot);
            if (p != null && p.Outcome != null)
            {
                if (reported) PendingRun.Clear(updatesRoot);
                else { p.Shown = true; p.Save(updatesRoot); }
            }
            UpdateState now = kind == "linux" && r.Outcome == Outcome.Ok ? updates.State() : null;
            bool windowsNext = UpdateDecision.WindowsAfterLinux(kind, r, now, BuildVersion.Version);
            string words = WindowsStep.Words(r, afterLinux);
            Invoke(delegate
            {
                stepRunning = false;
                if (windowsNext)
                {
                    log.Write("update: the Linux part now includes Domovoi " + now.TargetVersion + "; the Windows part is next");
                    updateState = now;
                    StartWindowsStep(now, false, asked, true);
                    return;
                }
                if (asked && !r.Ok && r.Outcome != Outcome.Declined)
                    MessageBox.Show(words, "Update Domovoi", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                else if (icon.Visible)
                    icon.ShowBalloonTip(15000, r.Ok ? "Domovoi is up to date" : "Domovoi's update didn't finish", words, r.Ok ? ToolTipIcon.Info : ToolTipIcon.Warning);
                Poll();
                PollUpdates();
            });
        }

        // The helper's copy goes to a new folder in dest (install-<time>);
        // its name comes back in a note (common\LogsFolder.cs), and that
        // folder, checked, is where this icon's own log goes too and what
        // Explorer opens. Without it (no helper, no permission, a failed
        // copy, a note that doesn't check out) both are dest itself.
        void SaveLogs()
        {
            string dest = Admin.LogsFolder();
            string helper = Admin.Helper();
            if (helper == null)
            {
                string mine = CopyOwnLogQuietly(dest);
                MessageBox.Show("Domovoi's own logs are in C:\\ProgramData\\Domovoi\\logs, which only an administrator can open, and Setup's helper that copies them isn't on this PC."
                    + (mine != null ? "\n\nThis icon's own log is in " + dest + "." : ""), "Save logs for support", MessageBoxButtons.OK, MessageBoxIcon.Information);
                if (mine != null) OpenFolder(dest);
                return;
            }
            if (MessageBox.Show("Domovoi's logs are in a folder only an administrator can open. Windows asks for permission next, then they're copied to a new folder in " + dest
                    + ".\n\nPasswords, tokens and setup codes are blanked as far as Domovoi can recognise them; look through the files before you share them.",
                    "Save logs for support", MessageBoxButtons.OKCancel, MessageBoxIcon.Information) != DialogResult.OK)
            {
                if (CopyOwnLogQuietly(dest) != null) OpenFolder(dest);
                return;
            }
            string note = LogsFolder.NewNoteId();
            string args = Admin.CopyLogsArguments(dest, note);
            ThreadPool.QueueUserWorkItem(delegate
            {
                string why = Admin.RunElevated(helper, args, 2 * 60 * 1000);
                // Taken (and deleted) whatever happened; only a finished
                // copy's folder is opened.
                string made = LogsFolder.TakeNote(dest, note);
                string folder = why == null ? LogsFolder.ToOpen(dest, made) : dest;
                log.Write("copy logs: " + (why ?? "done") + (why == null ? (folder != dest ? ", in " + folder : ", but its folder's name didn't come back; showing " + dest) : ""));
                string mine = CopyOwnLogQuietly(folder);
                ui.BeginInvoke(new Action(delegate
                {
                    if (why != null && why != "cancelled")
                        MessageBox.Show("The logs weren't copied: " + why + ".", "Save logs for support", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    if (why == null || mine != null) OpenFolder(folder);
                }));
            });
        }

        string CopyOwnLogQuietly(string dest)
        {
            try { return CopyOwnLog(dest); }
            catch (IOException e) { log.Write("copying the tray's log: " + e.Message); }
            catch (UnauthorizedAccessException e) { log.Write("copying the tray's log: " + e.Message); }
            return null;
        }

        // This icon's log, blanked like Setup's copies, into dest.
        string CopyOwnLog(string dest)
        {
            if (!File.Exists(log.Path)) return null;
            Directory.CreateDirectory(dest);
            string to = Path.Combine(dest, "tray-" + DateTime.Now.ToString("yyyyMMdd-HHmmss", System.Globalization.CultureInfo.InvariantCulture) + ".log");
            var sb = new StringBuilder();
            foreach (string line in File.ReadAllLines(log.Path)) sb.Append(Redact.Line(line)).Append("\r\n");
            using (var fs = new FileStream(to, FileMode.CreateNew, FileAccess.Write))
            {
                byte[] b = new UTF8Encoding(false).GetBytes(sb.ToString());
                fs.Write(b, 0, b.Length);
            }
            return to;
        }

        static void OpenFolder(string dir)
        {
            if (!Directory.Exists(dir)) return;
            try { Process.Start(new ProcessStartInfo(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe"), "\"" + dir.TrimEnd('\\') + "\\\"") { UseShellExecute = false }); }
            catch (System.ComponentModel.Win32Exception) { }
        }

        void Hide()
        {
            if (MessageBox.Show("Hide the Domovoi icon?\n\nDomovoi keeps running, and so does \"Keep this PC awake\". The icon comes back the next time you sign in, or when you start it again (Domovoi in the Start menu, or DomovoiTray.exe).",
                    "Hide this icon", MessageBoxButtons.OKCancel, MessageBoxIcon.Information) != DialogResult.OK)
                return;
            icon.Visible = false;
            log.Write("icon hidden");
        }

        // A second start (the Start menu's "Domovoi", or running the exe
        // again) asks the running tray for these.
        public void ShowIcon() { icon.Visible = true; }

        public void OpenDashboard() { OpenDomovoi(opt.WebUrl + "/"); }

        public void Invoke(Action a)
        {
            try { ui.BeginInvoke(a); }
            catch (InvalidOperationException) { }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                poll.Dispose();
                updatePoll.Dispose();
                remindTick.Dispose();
                clickWait.Dispose();
                Microsoft.Win32.SystemEvents.SessionSwitch -= OnSessionSwitch;
                icon.Visible = false;
                icon.Dispose();
                menu.Dispose();
                if (current != null) current.Dispose();
                ui.Dispose();
            }
            base.Dispose(disposing);
        }
    }

    public static class Folders
    {
        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        static extern int SHGetKnownFolderPath(ref Guid id, uint flags, IntPtr token, out IntPtr path);

        static readonly Guid DownloadsId = new Guid("374DE290-123F-4565-9164-39C4925E467B");

        public static string Downloads()
        {
            IntPtr p;
            Guid id = DownloadsId;
            if (SHGetKnownFolderPath(ref id, 0, IntPtr.Zero, out p) == 0)
            {
                try { return Marshal.PtrToStringUni(p); }
                finally { Marshal.FreeCoTaskMem(p); }
            }
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Downloads");
        }
    }
}
