// macOS Cocoa Workbench Embedding, Dark Appearance & WKWebView Adapter
// Replaces Win32-specific APIs in:
//   - src/lixteen/kicad_wb/lixteen_workbench_host.cpp (SetParent / WS_CHILD)
//   - engine/kicad/common/lixteen_theme_bridge.cpp    (dwmapi / AllowDarkModeForWindow)
//   - src/lixteen/kicad_wb/lixteen_webview_shared.h   (Edge WebView2 -> WKWebView)
// Link with: -framework Cocoa -framework WebKit

#if defined(__APPLE__)

#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

#include <string_view>

namespace lixteen::platform::macos
{

/// Applies macOS Sequoia-style unified dark/light titlebar and NSAppearance to a wxTopLevelWindow.
/// Pass `reinterpret_cast<void*>(topLevelWindow->GetHandle())` (an NSWindow* or NSView*).
void SyncMacWindowAppearance(void* native_handle, bool dark_mode)
{
    if (!native_handle)
    {
        return;
    }

    id obj = (__bridge id)native_handle;
    NSWindow* win = nil;
    if ([obj isKindOfClass:[NSWindow class]])
    {
        win = (NSWindow*)obj;
    }
    else if ([obj isKindOfClass:[NSView class]])
    {
        win = [(NSView*)obj window];
    }
    if (!win)
    {
        return;
    }

    NSAppearanceName name = dark_mode ? NSAppearanceNameDarkAqua : NSAppearanceNameAqua;
    win.appearance = [NSAppearance appearanceNamed:name];
    win.titlebarAppearsTransparent = YES;
    if (@available(macOS 11.0, *))
    {
        win.toolbarStyle = NSWindowToolbarStyleUnifiedCompact;
    }
}

/// Embeds a KiCad KIWAY_PLAYER's NSWindow contentView inside a Lixteen workbench tab's NSView.
/// On Windows, Lixteen mutates GWL_STYLE to WS_CHILD and calls ::SetParent(hwnd, tabHwnd).
/// On macOS Cocoa, top-level NSWindows cannot be reparented directly; instead we extract the
/// player's `contentView` (or its wxAuiManager root panel) and attach it as an AutoLayout subview
/// of the host tab container while ordering the detached shell NSWindow out.
bool EmbedPlayerContentViewInTab(void* player_nswindow_or_view, void* tab_nsview)
{
    if (!player_nswindow_or_view || !tab_nsview)
    {
        return false;
    }

    id srcObj = (__bridge id)player_nswindow_or_view;
    NSView* hostView = (__bridge NSView*)tab_nsview;
    NSView* childView = nil;
    NSWindow* srcWin = nil;

    if ([srcObj isKindOfClass:[NSWindow class]])
    {
        srcWin = (NSWindow*)srcObj;
        childView = srcWin.contentView;
    }
    else if ([srcObj isKindOfClass:[NSView class]])
    {
        childView = (NSView*)srcObj;
        srcWin = childView.window;
    }

    if (!childView || ![hostView isKindOfClass:[NSView class]])
    {
        return false;
    }

    // Keep childView alive while detaching from its original NSWindow
    [childView removeFromSuperview];
    if (srcWin)
    {
        [srcWin orderOut:nil];
    }

    childView.frame = hostView.bounds;
    childView.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    [hostView addSubview:childView];
    [hostView setNeedsLayout:YES];
    return true;
}

/// Configures a wxWebView's native WKWebView backend (replacing Edge WebView2 in lixteen_webview_shared.h).
void ConfigureMacWKWebView(void* wk_webview_handle, bool dark_mode)
{
    if (!wk_webview_handle)
    {
        return;
    }
    WKWebView* webView = (__bridge WKWebView*)wk_webview_handle;
    if (![webView isKindOfClass:[WKWebView class]])
    {
        return;
    }
    webView.appearance = [NSAppearance appearanceNamed:(dark_mode ? NSAppearanceNameDarkAqua
                                                                  : NSAppearanceNameAqua)];
    webView.allowsBackForwardNavigationGestures = YES;
}

/// Fire-and-forget JavaScript execution on WKWebView (equivalent to ExecuteWebView2ScriptFireAndForget).
bool ExecuteMacWKWebViewScript(void* wk_webview_handle, std::string_view js_utf8)
{
    if (!wk_webview_handle || js_utf8.empty())
    {
        return false;
    }
    WKWebView* webView = (__bridge WKWebView*)wk_webview_handle;
    if (![webView isKindOfClass:[WKWebView class]])
    {
        return false;
    }
    NSString* script = [[NSString alloc] initWithBytes:js_utf8.data()
                                                length:js_utf8.size()
                                              encoding:NSUTF8StringEncoding];
    if (!script)
    {
        return false;
    }
    [webView evaluateJavaScript:script completionHandler:nil];
    return true;
}

}  // namespace lixteen::platform::macos

#endif  // __APPLE__
