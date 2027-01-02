// helper reset-admin: the tray's "Reset the admin password...", run elevated
// after Windows' permission prompt (common\AdminReset.cs). It asks again
// (No is the default), sends DomovoiHost the hash of a code it makes, and
// only after "armed" shows the code in its own window. The helper's console
// is hidden, so everything the person reads is a window.
//
// The code is DRAWN, never a control's text: a program without
// administrator rights can often read an elevated window's text (window
// messages, UI Automation), and Ctrl+C copies a message box's. It can still
// be photographed from the screen.
//
// The code never goes to stdout, install.log or an exception.
//
// Exit 0: shown, or the person said No; 1: not started (the window said why).

using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.ServiceProcess;
using System.Threading;
using System.Windows.Forms;

namespace Domovoi.Windows.Helper
{
    static class AdminResetStep
    {
        const string Title = "Reset the admin password";

        [DllImport("kernel32.dll")]
        static extern IntPtr GetConsoleWindow();

        [DllImport("user32.dll")]
        static extern bool ShowWindow(IntPtr window, int command);

        public static int Run(Output o)
        {
            int exit = 1;
            var t = new Thread(delegate () { exit = RunWindows(o); });
            t.SetApartmentState(ApartmentState.STA);
            t.Start();
            t.Join();
            return exit;
        }

        static int RunWindows(Output o)
        {
            // The tray starts this hidden, and Windows ignores what a
            // program's FIRST ShowWindow asks for in favour of that: spend
            // it on the console, so the windows below do appear.
            ShowWindow(GetConsoleWindow(), 0);
            Application.EnableVisualStyles();
            try
            {
                string refusal = Preflight();
                if (refusal != null) return Refuse(o, refusal);
                if (Ask() != DialogResult.Yes)
                {
                    o.LogOnly("password reset: not confirmed");
                    return 0;
                }
                // The question may have stood a while.
                refusal = Preflight();
                if (refusal != null) return Refuse(o, refusal);
                string code = AdminReset.NewCode();
                string why = Arm(AdminReset.Hash(code));
                // Looked at once more, right before the code goes on screen.
                if (why == null) why = Preflight();
                if (why != null) return Refuse(o, why);
                o.LogOnly("password reset: a code was shown");
                using (var w = new AdminResetWindow(code, DateTime.Now.AddMinutes(AdminReset.CodeMinutes))) w.ShowDialog();
                return 0;
            }
            catch (Exception e)
            {
                o.LogOnly("password reset failed: " + e.GetType().Name + ": " + e.Message);
                return Refuse(o, AdminReset.Failed);
            }
        }

        static string Preflight()
        {
            using (var s = HostService.Find())
            {
                if (s == null) return AdminReset.NotRunning;
                s.Refresh();
                if (s.Status != ServiceControllerStatus.Running) return AdminReset.NotRunning;
            }
            // Not HouseDoor.SomeoneElse, which answers "no" when Windows'
            // port table can't be read: here that stops the reset (the
            // exception ends in Run's "couldn't start").
            bool taken = false;
            foreach (Listener l in PortScan.Listeners())
                if (l.Port == HouseDoor.DashboardPort || l.Port == HouseDoor.CorePort) taken = true;
            return AdminReset.Refusal(taken, NetworkMode.Read(Path.Combine(Paths.HostOut, NetworkMode.TrayFile), DateTime.UtcNow));
        }

        // A message box with no owner can open behind other windows: give it one.
        static DialogResult Box(string text, MessageBoxButtons buttons, MessageBoxIcon icon)
        {
            using (var owner = new Form())
            {
                owner.TopMost = true;
                owner.ShowInTaskbar = false;
                owner.Opacity = 0;
                owner.FormBorderStyle = FormBorderStyle.None;
                owner.Size = new Size(1, 1);
                owner.StartPosition = FormStartPosition.CenterScreen;
                owner.Show();
                owner.Activate();
                return MessageBox.Show(owner, text, Title, buttons, icon, MessageBoxDefaultButton.Button2);
            }
        }

        static DialogResult Ask()
        {
            return Box("Reset the admin password?\n\nYou'll get a one-time code to type into the dashboard on this PC, with a new password. "
                + "Your old password keeps working until then. Your household will see that it was reset.",
                MessageBoxButtons.YesNo, MessageBoxIcon.Warning);
        }

        static int Refuse(Output o, string why)
        {
            o.Kv("error", why);
            o.LogOnly("password reset refused: " + why);
            Box(why, MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 1;
        }

        // Null when DomovoiHost armed the code, else what to say.
        static string Arm(string codeHash)
        {
            if (!Directory.Exists(Paths.HostIn)) return AdminReset.NotRunning;
            string id = Guid.NewGuid().ToString("N");
            string reqFile = Paths.RequestFile(id), respFile = Paths.ResponseFile(id);
            Json.WriteFile(reqFile, AdminReset.Request(codeHash, DateTime.UtcNow));
            Dictionary<string, object> resp;
            try
            {
                DateTime until = DateTime.UtcNow.AddSeconds(120);
                while (!File.Exists(respFile))
                {
                    if (DateTime.UtcNow > until) return AdminReset.NotRunning;
                    Thread.Sleep(300);
                }
                Thread.Sleep(200);
                resp = Steps.ReadHostFile(respFile);
            }
            finally
            {
                try { File.Delete(reqFile); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
            return Said(resp);
        }

        // DomovoiHost's answer: null only for a well-formed "armed".
        public static string Said(Dictionary<string, object> resp)
        {
            if (resp == null) return AdminReset.Failed;
            if (Json.Str(resp, "error") == "unknown request") return AdminReset.UpdateFirst;
            if (Json.Bool(resp, "ok") != true)
            {
                string error = Json.Str(resp, "error");
                return AdminReset.IsKnownMessage(error) ? error : AdminReset.Failed;
            }
            string result = Json.Str(resp, "result");
            if (result == AdminReset.NotSetUp) return AdminReset.NoPassword;
            return result == AdminReset.Armed ? null : AdminReset.Failed;
        }
    }

    // The code, drawn, with what to do with it. It closes with the person,
    // and blanks the code when it has run out.
    sealed class AdminResetWindow : Form
    {
        string shown;
        readonly Panel codeArea = new Panel();

        public AdminResetWindow(string code, DateTime until)
        {
            shown = AdminReset.Display(code);
            Text = "Reset the admin password";
            ClientSize = new Size(460, 300);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            TopMost = true;
            StartPosition = FormStartPosition.CenterScreen;
            var steps = new Label();
            steps.SetBounds(20, 16, 420, 96);
            steps.Text = "1. On this PC, open http://localhost:6369\n"
                + "2. Open Settings, choose sign in, then Forgot password?\n"
                + "3. Type this code and your new password.";
            codeArea.SetBounds(20, 120, 420, 60);
            codeArea.BackColor = Color.White;
            codeArea.BorderStyle = BorderStyle.FixedSingle;
            codeArea.Paint += delegate (object sender, PaintEventArgs e)
            {
                using (var font = new Font(FontFamily.GenericMonospace, 24f, FontStyle.Bold))
                using (var centre = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
                    e.Graphics.DrawString(shown, font, Brushes.Black, codeArea.ClientRectangle, centre);
            };
            var note = new Label();
            note.SetBounds(20, 192, 420, 56);
            note.Text = "The code works once, until " + until.ToString("t", CultureInfo.CurrentCulture)
                + ". Your old password keeps working until then.";
            var close = new Button();
            close.Text = "Close";
            close.SetBounds(350, 256, 90, 30);
            close.Click += delegate { Close(); };
            Controls.AddRange(new Control[] { steps, codeArea, note, close });
            CancelButton = close;
            var timer = new System.Windows.Forms.Timer();
            timer.Interval = AdminReset.CodeMinutes * 60 * 1000;
            timer.Tick += delegate
            {
                timer.Stop();
                shown = "";
                codeArea.Invalidate();
                note.Text = "This code has run out. Start again from the Domovoi icon.";
            };
            Shown += delegate { Activate(); timer.Start(); };
            FormClosed += delegate { timer.Dispose(); };
        }
    }
}
