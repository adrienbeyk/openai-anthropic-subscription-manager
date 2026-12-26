import Foundation

@main struct AccountOperationTests {
    struct Failure: Error {}
    static func main() throws {
        var passed = 0
        func check(_ title: String, _ body: () throws -> Void) rethrows {
            try body(); passed += 1
        }
        func scenario(_ provider: Provider = .anthropic, _ command: String = "switch", running: Bool = true,
                      launch: Bool = true, failAt: String? = nil, expected: [String]) {
            var events: [String] = []
            let operation = AccountOperation(run: { p, cmd, value in
                events.append("\(p.rawValue):\(cmd):\(value ?? "")")
                if failAt == cmd { throw Failure() }; return Data("{}".utf8)
            }, closeClaude: {
                events.append("quit"); if failAt == "quit" { throw Failure() }; return running
            }, openClaude: { events.append("reopen") })
            do {
                _ = try operation.perform(provider, command, "work", launch: launch)
                precondition(failAt == nil, "Expected a failure")
            } catch { precondition(failAt != nil, "Unexpected failure") }
            precondition(events == expected, "Wrong lifecycle: \(events), expected \(expected)")
        }
        check("Codex still delegates directly") {
            scenario(.openai, expected: ["openai:switch:work"])
        }
        check("One Claude selection handles quit, switch and reopen") {
            scenario(expected: ["anthropic:preflight:work", "quit", "anthropic:switch:work", "reopen"])
        }
        check("Capture quits and reopens automatically") {
            scenario(.anthropic, "save", expected: ["anthropic:preflight:", "quit", "anthropic:save:work", "reopen"])
        }
        check("Unsupported state never quits Claude") {
            scenario(failAt: "preflight", expected: ["anthropic:preflight:work"])
        }
        check("Rejected quit never writes credentials") {
            scenario(failAt: "quit", expected: ["anthropic:preflight:work", "quit"])
        }
        check("Failed switch reopens an app that was running") {
            scenario(failAt: "switch", expected: ["anthropic:preflight:work", "quit", "anthropic:switch:work", "reopen"])
        }
        check("Failed switch leaves a previously closed app closed") {
            scenario(running: false, failAt: "switch", expected: ["anthropic:preflight:work", "quit", "anthropic:switch:work"])
        }
        check("Successful switch opens a previously closed app") {
            scenario(running: false, expected: ["anthropic:preflight:work", "quit", "anthropic:switch:work", "reopen"])
        }
        check("Saving a closed login does not launch Claude") {
            scenario(.anthropic, "save", running: false, launch: false, expected: ["anthropic:preflight:", "quit", "anthropic:save:work"])
        }
        check("Undo uses the recovery preflight") {
            scenario(.anthropic, "undo", expected: ["anthropic:preflight-undo:", "quit", "anthropic:undo:work", "reopen"])
        }
        check("Add Claude account preflights, quits normally, and opens native sign-in") {
            scenario(.anthropic, "add", expected: ["anthropic:preflight-login:", "quit", "anthropic:add:work", "reopen"])
        }
        check("New Claude login seeds history with the same automatic lifecycle") {
            scenario(.anthropic, "sync-history", expected: ["anthropic:preflight:", "quit", "anthropic:sync-history:work", "reopen"])
        }
        try check("Automatic account labels are shown instead of storage IDs") {
            let data = Data(#"{"name":"auto-private-id","identity":"account-id","display_name":"personal@example.com"}"#.utf8)
            let profile = try JSONDecoder().decode(AccountProfile.self, from: data)
            precondition(profile.title == "personal@example.com")
        }
        try check("Existing Codex profile names remain unchanged") {
            let data = Data(#"{"name":"work","identity":"account-id"}"#.utf8)
            let profile = try JSONDecoder().decode(AccountProfile.self, from: data)
            precondition(profile.title == "work")
        }
        try check("Email wins over labels; limits decode with reset times") {
            let data = Data(#"{"name":"auto-x","identity":"id","display_name":"Claude ed77","email":"a@example.com","plan":"Max","active":true,"windows":[{"label":"5h","used":71.5,"resets_at":1797289200},{"label":"Week","used":0,"renewed":true}]}"#.utf8)
            let profile = try JSONDecoder().decode(AccountProfile.self, from: data)
            precondition(profile.title == "a@example.com" && profile.isActive && profile.plan == "Max")
            precondition(profile.meters.count == 2 && profile.meters[0].resetsAt == Date(timeIntervalSince1970: 1797289200))
            precondition(profile.meters[1].renewed == true && profile.meters[1].resetsAt == nil)
        }
        check("A second Claude copy is recognised by its own data folder") {
            precondition(!ClaudeLifecycle.isOtherCopy(getpid()))
            func started(_ folder: String) -> Process {
                let p = Process()
                p.executableURL = URL(fileURLWithPath: "/bin/sh")
                // "; :" keeps the shell (and this argument) alive instead of letting it become plain sleep.
                p.arguments = ["-c", "sleep 5; :", "--user-data-dir=" + folder]
                try! p.run()
                return p
            }
            let other = started("/tmp/Claude-Side/abcd1234"), main = started(ClaudeLifecycle.canonical)
            defer { other.terminate(); main.terminate() }
            precondition(ClaudeLifecycle.isOtherCopy(other.processIdentifier))
            precondition(!ClaudeLifecycle.isOtherCopy(main.processIdentifier))
        }
        try check("Side-by-side and usage sign-in states decode") {
            let data = Data(#"{"name":"b","identity":"b","side":true,"limits_connected":false}"#.utf8)
            let profile = try JSONDecoder().decode(AccountProfile.self, from: data)
            precondition(profile.isSide && profile.needsUsageSignIn && !profile.isActive)
            let codex = try JSONDecoder().decode(AccountProfile.self, from: Data(#"{"name":"w","identity":"w"}"#.utf8))
            precondition(!codex.isSide && !codex.needsUsageSignIn)
        }
        try check("Pre-write shutdown conflict retries without another quit or reopen") {
            var attempts = 0, quits = 0, opens = 0, checks = 0
            let op = AccountOperation(run: { _, command, _ in
                if command == "preflight" { checks += 1 }
                if command == "switch" {
                    attempts += 1
                    if attempts == 1 { throw ServiceFailure(message: "Claude data changed before the switch. Retry after closing Claude.") }
                }
                return Data("{}".utf8)
            }, closeClaude: { quits += 1; return true }, openClaude: { opens += 1 })
            _ = try op.perform(.anthropic, "switch", "work", launch: true)
            precondition(attempts == 2 && quits == 1 && opens == 1 && checks == 2)
        }
        check("Repeated pre-write conflicts stop after three attempts") {
            var attempts = 0, opens = 0
            let op = AccountOperation(run: { _, command, _ in
                if command == "switch" { attempts += 1; throw ServiceFailure(message: "Claude data changed before the switch. Retry after closing Claude.") }
                return Data("{}".utf8)
            }, closeClaude: { true }, openClaude: { opens += 1 })
            do { _ = try op.perform(.anthropic, "switch", "work", launch: true); preconditionFailure() } catch {}
            precondition(attempts == 3 && opens == 1)
        }
        check("A switch still running is never followed by opening Claude") {
            var opens = 0
            let op = AccountOperation(run: { _, command, _ in
                if command == "switch" { throw ServiceFailure(message: "still running", unfinished: true) }
                return Data("{}".utf8)
            }, closeClaude: { true }, openClaude: { opens += 1 })
            do { _ = try op.perform(.anthropic, "switch", "work", launch: true); preconditionFailure() } catch {}
            precondition(opens == 0)
        }
        func shell(_ script: String) -> Process {
            let p = Process(); p.executableURL = URL(fileURLWithPath: "/bin/sh"); p.arguments = ["-c", script]; return p
        }
        check("A stuck check is stopped, a login change is never cut off") {
            let deaf = shell("trap '' TERM; while :; do sleep 0.2; done"), start = Date()
            do { _ = try AccountService.finish(deaf, within: Patience(seconds: 0.5, stop: true), grace: 0.5); preconditionFailure() } catch {}
            precondition(!deaf.isRunning && Date().timeIntervalSince(start) < 5)
            let change = shell("sleep 3")
            do { _ = try AccountService.finish(change, within: Patience(seconds: 0.3, stop: false)); preconditionFailure() }
            catch { precondition((error as? ServiceFailure)?.unfinished == true) }
            precondition(change.isRunning)
            precondition(!Patience.of("switch").stop && !Patience.of("undo").stop && Patience.of("status").stop)
        }
        try check("Switch works while account checks are frozen") {
            let folder = FileManager.default.temporaryDirectory.appendingPathComponent("switcher-test-" + UUID().uuidString)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            defer { try? FileManager.default.removeItem(at: folder) }
            let log = folder.appendingPathComponent("log"), script = folder.appendingPathComponent("handler.py")
            try Data("""
            import json, sys, time
            open(\(String(reflecting: log.path)), 'a').write(' '.join(sys.argv[1:]) + '\\n')
            if sys.argv[2] == 'status': time.sleep(9)
            print(json.dumps({'message': 'Codex now uses b@example.com.'}))
            """.utf8).write(to: script)
            AccountService.shared.handler = script.path
            let model = AccountModel(), start = Date()
            model.refresh()
            RunLoop.main.run(until: Date().addingTimeInterval(0.5))
            let row = try JSONDecoder().decode(AccountProfile.self, from: Data(#"{"name":"b","identity":"b","email":"b@example.com"}"#.utf8))
            model.switchTo(.openai, row)
            precondition(model.busy == "Switching Codex to b@example.com…")  // The click is answered at once.
            var seen = ""
            while !seen.contains("openai switch b"), Date().timeIntervalSince(start) < 8 {
                RunLoop.main.run(until: Date().addingTimeInterval(0.1))
                seen = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
            }
            precondition(seen.contains("openai switch b"), "The click was lost behind a frozen check")
        }
        try check("The newest step of the running action is shown, never an older one") {
            let file = FileManager.default.temporaryDirectory.appendingPathComponent("switcher-log-" + UUID().uuidString)
            defer { try? FileManager.default.removeItem(at: file) }
            ActivityLog.file = file
            precondition(ActivityLog.step(since: Date()) == nil)
            try Data("2026-01-01 10:00:00 step: Closing ChatGPT\n2026-01-01 10:00:04 step: Opening ChatGPT\n2026-01-01 10:00:05 done: openai switch b in 5.0s\n".utf8).write(to: file)
            let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd HH:mm:ss"
            precondition(ActivityLog.step(since: f.date(from: "2026-01-01 10:00:00")!) == "Opening ChatGPT")
            precondition(ActivityLog.step(since: f.date(from: "2026-01-01 10:00:06")!) == nil)
        }
        check("A program that has ended is told apart from a running one") {
            precondition(!ClaudeLifecycle.isDead(getpid()))
            let p = shell("exit 0"); try! p.run(); p.waitUntilExit()
            precondition(ClaudeLifecycle.isDead(p.processIdentifier))
        }
        print("Passed \(passed) lifecycle and label checks.")
    }
}
