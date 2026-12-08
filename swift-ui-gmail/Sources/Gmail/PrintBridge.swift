import AppKit
import WebKit

/// WKWebView on macOS silently ignores `window.print()`. Gmail's "Print" / "Print all"
/// opens a print-view popup that calls it on load, so we forward the call to native code
/// and run an NSPrintOperation for that web view.
enum PrintBridge {
    static let handlerName = "gmailPrint"

    static let script = """
    (function () {
      if (window.__gmailWrapperPrintShim) { return; }
      window.__gmailWrapperPrintShim = true;
      window.print = function () {
        try { window.webkit.messageHandlers.\(handlerName).postMessage({}); } catch (e) {}
      };
    })();
    """

    /// Shows the print panel for `webView`, as a sheet when it has a window.
    @MainActor
    static func print(_ webView: WKWebView, completion: @escaping () -> Void = {}) {
        let info = (NSPrintInfo.shared.copy() as? NSPrintInfo) ?? NSPrintInfo.shared
        info.horizontalPagination = .fit
        info.verticalPagination = .automatic
        info.isHorizontallyCentered = false
        info.isVerticallyCentered = false
        info.topMargin = 36
        info.bottomMargin = 36
        info.leftMargin = 36
        info.rightMargin = 36

        let op = webView.printOperation(with: info)
        op.showsPrintPanel = true
        op.showsProgressPanel = true
        op.jobTitle = webView.title
        // Without a frame, WebKit's print view lays out at zero size and prints blank pages.
        op.view?.frame = webView.bounds

        if let window = webView.window {
            let target = PrintCompletion(completion)
            op.runModal(
                for: window,
                delegate: target,
                didRun: #selector(PrintCompletion.printOperationDidRun(_:success:contextInfo:)),
                contextInfo: nil
            )
        } else {
            op.run()
            completion()
        }
    }
}

/// Target for NSPrintOperation's sheet callback; keeps itself alive until it fires.
private final class PrintCompletion: NSObject {
    private var completion: (() -> Void)?
    private var keepAlive: PrintCompletion?

    init(_ completion: @escaping () -> Void) {
        self.completion = completion
        super.init()
        keepAlive = self
    }

    @objc func printOperationDidRun(_ op: NSPrintOperation, success: Bool, contextInfo: UnsafeMutableRawPointer?) {
        completion?()
        completion = nil
        keepAlive = nil
    }
}
