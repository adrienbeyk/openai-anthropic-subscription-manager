import AppKit
import Combine
import SwiftUI

final class AppDelegate: NSObject, NSApplicationDelegate, NSPopoverDelegate {
    let model = AccountModel()
    var statusItem: NSStatusItem!
    let popover = NSPopover()
    var refreshTimer: Timer?
    var usageTimer: Timer?
    private var working: AnyCancellable?

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let button = statusItem.button {
            // The panel closes when another app comes forward, so the icon shows that work goes on.
            working = model.$busy.map { $0 != nil }.removeDuplicates().sink { busy in
                button.image = NSImage(systemSymbolName: busy ? "arrow.triangle.2.circlepath" : "person.2.crop.square.stack",
                                       accessibilityDescription: busy ? "AI Subscription Manager, working" : "AI Subscription Manager")
                button.image?.isTemplate = true
            }
            button.target = self
            button.action = #selector(toggle(_:))
        }
        let host = NSHostingController(rootView: MenuPanel(model: model))
        host.sizingOptions = [.preferredContentSize]
        popover.contentViewController = host
        popover.behavior = .transient
        popover.animates = true
        popover.delegate = self
        model.dismiss = { [weak self] in self?.popover.performClose(nil) }

        model.opened()
        // Status is cheap and also saves a newly signed-in Claude login; limits are
        // only rechecked when stale (in-use Claude 5 min, saved accounts hourly).
        refreshTimer = Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { [weak self] _ in
            guard let self, self.model.busy == nil else { return }
            self.model.refresh()
        }
        usageTimer = Timer.scheduledTimer(withTimeInterval: 300, repeats: true) { [weak self] _ in
            guard let self, self.model.busy == nil else { return }
            self.model.checkUsage()
        }
    }

    @objc func toggle(_ sender: Any?) {
        if popover.isShown {
            popover.performClose(sender)
        } else if let button = statusItem.button {
            model.opened()
            popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
            popover.contentViewController?.view.window?.makeKey()
        }
    }

    func popoverDidClose(_ notification: Notification) {
        model.selection = nil
        if model.busy == nil { model.notice = nil }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        toggle(nil)
        return false
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        // A sign-in waiting in the browser must not hold up quitting or a restart.
        if model.canCancel { model.cancel(); return .terminateNow }
        return model.busy == nil ? .terminateNow : .terminateCancel
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
