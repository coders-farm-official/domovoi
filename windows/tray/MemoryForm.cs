// The tray's "Memory: using A of B GB - change": the same slider and words
// as Setup's memory page (common\MemoryShare.cs). It only picks; TrayApp
// asks for the restart's confirmation and runs the helper elevated.

using System;
using System.Drawing;
using System.Windows.Forms;

namespace Domovoi.Windows.Tray
{
    public sealed class MemoryForm : Form
    {
        readonly MemoryReport report;
        readonly TrackBar slider = new TrackBar();
        readonly Label headline = new Label();
        readonly Label value = new Label();
        readonly Label notes = new Label();
        readonly Button save = new Button();
        readonly Button restart = new Button();

        // What was picked, and whether a restart was asked for.
        public int PickedGb { get { return slider.Value; } }
        public bool RestartAsked { get; private set; }

        public MemoryForm(MemoryReport r, DateTime nowUtc)
        {
            report = r;
            Text = "How much memory Domovoi may use";
            Icon = Icons.App(32);
            Font = SystemFonts.MessageBoxFont;
            AutoScaleMode = AutoScaleMode.Dpi;
            AutoScaleDimensions = new SizeF(96f, 96f);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            ShowInTaskbar = true;
            StartPosition = FormStartPosition.CenterScreen;
            AutoSize = true;
            AutoSizeMode = AutoSizeMode.GrowAndShrink;

            const int W = 460;
            var flow = new FlowLayoutPanel
            {
                FlowDirection = FlowDirection.TopDown,
                WrapContents = false,
                AutoSize = true,
                AutoSizeMode = AutoSizeMode.GrowAndShrink,
                Padding = new Padding(14, 12, 14, 12),
            };
            Controls.Add(flow);

            headline.Font = new Font(Font, FontStyle.Bold);
            flow.Controls.Add(Wrapped(headline, W));
            flow.Controls.Add(Wrapped(new Label { Text = MemoryShare.WhatItIs }, W));

            slider.Minimum = r.MinGb;
            slider.Maximum = Math.Max(r.MinGb, r.MaxGb);
            slider.Value = Math.Min(slider.Maximum, Math.Max(slider.Minimum, r.CapGb));
            slider.TickFrequency = slider.Maximum - slider.Minimum > 32 ? 8 : slider.Maximum - slider.Minimum > 16 ? 4 : 1;
            slider.SmallChange = 1;
            slider.LargeChange = 4;
            slider.Width = W;
            slider.Enabled = slider.Maximum > slider.Minimum;
            slider.AccessibleName = "Memory limit in GB";
            slider.ValueChanged += delegate { ShowSize(slider.Value); };
            flow.Controls.Add(slider);

            var ends = new TableLayoutPanel { ColumnCount = 3, RowCount = 1, Width = W, Height = 22, Margin = new Padding(3, 0, 3, 6) };
            ends.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 33));
            ends.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 34));
            ends.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 33));
            ends.Controls.Add(new Label { Text = Inv.S(r.MinGb) + " GB", AutoSize = true, Anchor = AnchorStyles.Left }, 0, 0);
            value.AutoSize = true;
            value.Anchor = AnchorStyles.None;
            value.Font = new Font(Font, FontStyle.Bold);
            ends.Controls.Add(value, 1, 0);
            ends.Controls.Add(new Label { Text = Inv.S(r.MaxGb) + " GB", AutoSize = true, Anchor = AnchorStyles.Right }, 2, 0);
            flow.Controls.Add(ends);
            if (!slider.Enabled)
                flow.Controls.Add(Wrapped(new Label { Text = "This PC has room for " + Inv.S(r.MinGb) + " GB only: Domovoi never runs with less, and Windows keeps 4 GB for itself." }, W));

            flow.Controls.Add(Wrapped(notes, W));
            flow.Controls.Add(Wrapped(new Label { Text = MemoryShare.Cost }, W));
            flow.Controls.Add(Wrapped(new Label { Text = MemoryShare.TaskManager }, W));
            flow.Controls.Add(Wrapped(new Label { Text = MemoryShare.Scope }, W));
            string running = MemoryShare.RestartLine(r, nowUtc);
            if (running != null)
                flow.Controls.Add(Wrapped(new Label { Text = "Domovoi still runs on about " + MemoryShare.Gb(r.RunningMib.Value) + " GB until it restarts." }, W));
            flow.Controls.Add(Wrapped(new Label { Text = MemoryShare.Applies }, W));

            var buttons = new FlowLayoutPanel { FlowDirection = FlowDirection.RightToLeft, Width = W, AutoSize = true, Margin = new Padding(0, 8, 0, 0) };
            var cancel = new Button { Text = "Cancel", AutoSize = true, DialogResult = DialogResult.Cancel };
            restart.Text = "Save and restart Domovoi...";
            restart.AutoSize = true;
            restart.Click += delegate { RestartAsked = true; DialogResult = DialogResult.OK; };
            save.Text = "Save";
            save.AutoSize = true;
            save.Click += delegate { RestartAsked = false; DialogResult = DialogResult.OK; };
            buttons.Controls.Add(cancel);
            buttons.Controls.Add(restart);
            buttons.Controls.Add(save);
            flow.Controls.Add(buttons);
            AcceptButton = save;
            CancelButton = cancel;
            ShowSize(slider.Value);
        }

        static Label Wrapped(Label l, int width)
        {
            l.AutoSize = true;
            l.MaximumSize = new Size(width, 0);
            l.Margin = new Padding(3, 3, 3, 6);
            return l;
        }

        void ShowSize(int gb)
        {
            headline.Text = MemoryShare.Headline(gb, report.RamGb);
            value.Text = Inv.S(gb) + " GB";
            notes.Text = string.Join("\n", MemoryShare.Notes(gb).ToArray());
            notes.ForeColor = MemoryShare.Warns(gb) ? Color.DarkRed : SystemColors.ControlText;
            bool changed = gb != report.CapGb;
            save.Enabled = changed;
            // A restart is worth it for a new size, or when Domovoi still
            // runs on another size than the one saved.
            restart.Enabled = changed || report.RestartNeeded;
        }
    }
}
