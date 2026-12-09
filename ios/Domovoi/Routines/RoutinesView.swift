import DomovoiKit
import SwiftUI

/// Tools → Routines (1.6.0): the household's routines, each with Run now
/// and its log (``RoutinesModel``). Making, changing and deleting are the
/// dashboard's, so there is no edit control here, only a link there.
struct RoutinesView: View {

    let model: ShellModel

    @State private var routines: RoutinesModel?
    @State private var visible = false
    @Environment(\.openURL) private var openURL

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(RoutinesStrings.title)
                        .font(.title2.weight(.semibold))
                        .accessibilityAddTraits(.isHeader)
                    Text(RoutinesStrings.sub)
                        .font(.subheadline)
                        .foregroundStyle(Color.fgMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let routines {
                    content(routines)
                }
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .task {
            if routines == nil {
                routines = RoutinesModel(container: model.container)
            }
            routines?.start()
        }
        .onAppear { visible = true }
        .onDisappear {
            visible = false
            routines?.stop()
        }
        .onChange(of: routines?.toast) { _, said in
            guard said != nil, let text = routines?.takeToast() else { return }
            model.showToast(text)
        }
        .onChange(of: model.inputs.serverURL) { _, _ in
            guard visible else { return }
            routines?.start()
        }
    }

    @ViewBuilder
    private func content(_ r: RoutinesModel) -> some View {
        if r.refused {
            empty(RoutinesStrings.pairedOnly, RoutinesStrings.pairedOnlySub)
        } else if let list = r.routines {
            if list.isEmpty {
                empty(RoutinesStrings.empty, RoutinesStrings.emptySub)
            } else {
                ForEach(list) { routine in
                    RoutineCardView(routine: routine, model: r)
                }
            }
            dashboardLink
        } else if r.list.error != nil {
            note(RoutinesStrings.couldNotLoad)
        } else {
            note(RoutinesStrings.loading)
        }
    }

    private func empty(_ title: String, _ sub: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.headline)
            Text(sub)
                .font(.subheadline)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func note(_ text: String) -> some View {
        Text(text)
            .font(.subheadline)
            .foregroundStyle(Color.fgMuted)
            .fixedSize(horizontal: false, vertical: true)
    }

    /// Where routines are made: the dashboard.
    @ViewBuilder
    private var dashboardLink: some View {
        VStack(alignment: .leading, spacing: 4) {
            note(RoutinesStrings.editOnDashboard)
            if let url = DashboardPage.url(serverURL: model.inputs.serverURL, page: "routines").flatMap(URL.init(string:)) {
                Button {
                    openURL(url)
                } label: {
                    Label(RoutinesStrings.openOnDashboard, systemImage: "arrow.up.forward.square")
                        .font(.subheadline)
                        .frame(minHeight: 44)
                        .contentShape(.rect)
                }
                .buttonStyle(.plain)
                .foregroundStyle(Color.brandInk)
            }
        }
        .padding(.top, 4)
    }
}

/// One routine: its name, what to say, its schedule and conditions, how
/// its last run went, Run now, and its log behind "show the log". Every
/// string but the fixed ones is the household's, drawn verbatim.
struct RoutineCardView: View {

    let routine: Routine
    let model: RoutinesModel

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(verbatim: routine.name)
                    .font(.headline)
                    .fixedSize(horizontal: false, vertical: true)
                if !routine.enabled {
                    HomeTonePill(label: RoutinesStrings.off, tone: .idle)
                }
                Spacer(minLength: 8)
                runButton
            }
            if !routine.say.isEmpty {
                line(RoutinesStrings.say(routine.say))
            }
            if let note = routine.nameNote {
                line(note)
            }
            line(RoutinesStrings.scheduleLine(routine))
            if !routine.conditionText.isEmpty {
                line(RoutinesStrings.onlyIf(routine.conditionText))
            }
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                line(RoutinesStrings.steps(routine.stepCount))
                if let result = routine.lastResult {
                    line(RoutinesStrings.lastRun(RoutinesStrings.when(routine.lastRunAt)))
                    HomeTonePill(label: RoutineResult.label(result), tone: RoutineResult.tone(result))
                } else {
                    line(RoutinesStrings.neverRun)
                }
            }
            if let detail = routine.lastDetail {
                line(detail)
            }
            Button {
                model.toggleLog(routine.id)
            } label: {
                Text(model.openLogs.contains(routine.id) ? RoutinesStrings.hideLog : RoutinesStrings.showLog)
                    .font(.subheadline)
                    .frame(minHeight: 44)
                    .contentShape(.rect)
            }
            .buttonStyle(.plain)
            .foregroundStyle(Color.brandInk)
            if model.openLogs.contains(routine.id) {
                log
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private var runButton: some View {
        let running = model.running == routine.id
        return Button {
            model.run(routine)
        } label: {
            Label(running ? RoutinesStrings.running : RoutinesStrings.runNow, systemImage: "play.fill")
                .font(.subheadline.weight(.semibold))
                .padding(.horizontal, 12)
                .frame(minHeight: 44)
                .contentShape(Capsule())
        }
        .buttonStyle(InkOutlineButtonStyle(ink: Color.brandInk))
        .disabled(model.running != nil)
        .accessibilityLabel(RoutinesStrings.runLabel(routine.name))
    }

    @ViewBuilder
    private var log: some View {
        if let detail = model.logs[routine.id] {
            if detail.runs.isEmpty {
                line(RoutinesStrings.neverRanYet)
            } else {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(detail.runs) { run in
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(alignment: .firstTextBaseline, spacing: 6) {
                                HomeTonePill(label: RoutineResult.label(run.result), tone: RoutineResult.tone(run.result))
                                line(RoutinesStrings.runLine(RoutinesStrings.when(run.startedAt),
                                                             trigger: RoutineResult.trigger(run.trigger)))
                            }
                            if let d = run.detail { line(d) }
                            ForEach(run.problems, id: \.self) { line($0) }
                        }
                    }
                }
            }
        } else if model.logFailed.contains(routine.id) {
            line(RoutinesStrings.couldNotLoadLog)
        } else {
            line(RoutinesStrings.logLoading)
        }
    }

    private func line(_ text: String) -> some View {
        Text(verbatim: text)
            .font(.subheadline)
            .foregroundStyle(Color.fgMuted)
            .fixedSize(horizontal: false, vertical: true)
    }
}
