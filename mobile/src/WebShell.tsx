/**
 * The web app in a web view, plus the native parts it cannot do itself:
 * sign-in in the system browser, push, Apple Wallet, file downloads, Android back,
 * app links and notification taps. The web app's own app bar and tab bar
 * (static/js/app-nav.js) do the navigation; the user agent suffix turns them on.
 */
import * as Linking from "expo-linking";
import * as Notifications from "expo-notifications";
import { File, Paths } from "expo-file-system";
import * as Sharing from "expo-sharing";
import { StatusBar } from "expo-status-bar";
import * as WebBrowser from "expo-web-browser";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Alert, BackHandler, Platform, Pressable, StyleSheet, Text, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { WebView, type WebViewMessageEvent, type WebViewNavigation, type WebViewProps } from "react-native-webview";
import type {
  FileDownloadEvent,
  ShouldStartLoadRequest,
  WebViewOpenWindowEvent,
} from "react-native-webview/lib/WebViewTypes";

import { APP_VERSION, BASE_URL, COLORS, PLATFORM, t, USER_AGENT_SUFFIX } from "./config";
import { classify, inAppPath } from "./links";
import { signIn, type ExchangeSource } from "./login";
import { enablePush, existingToken, notificationUrl } from "./push";
import { markPushAsked, pushAskedBefore } from "./storage";

type Source = { uri: string; headers?: Record<string, string> };
type WebViewHandle = WebView<object>;
// The class is typed WebView<P = undefined> (props & undefined = never under strict); give JSX the plain props.
const Web = WebView as unknown as React.ComponentType<WebViewProps & React.RefAttributes<WebViewHandle>>;

const MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024;

function js(value: unknown): string {
  return JSON.stringify(value).replace(/</g, "\\u003c");
}

/** Runs in the page before its own scripts: marks the page as running in the app. */
function beforeContent(pushToken: string | undefined): string {
  const app = { platform: PLATFORM, version: APP_VERSION, pushToken: pushToken ?? "" };
  return `window.LLApp = ${js(app)};
    document.documentElement.classList.add('ll-standalone', 'll-native');
    true;`;
}

/** Runs after each load: tells the shell the page's theme colour (pub look) for the status bar. */
const AFTER_LOAD = `(function () {
  var meta = document.querySelector('meta[name="theme-color"]');
  if (window.ReactNativeWebView && meta) {
    window.ReactNativeWebView.postMessage(JSON.stringify({ type: 'theme', color: meta.content }));
  }
})(); true;`;

/** Fetch a download inside the page (it has the session cookie) and pass it to the shell as base64. */
function fetchDownload(url: string): string {
  return `(function () {
  fetch(${js(url)}, { credentials: 'same-origin' }).then(function (r) {
    if (!r.ok) throw new Error('HTTP ' + r.status);
    var name = 'download';
    var cd = r.headers.get('content-disposition') || '';
    var m = /filename\\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(cd);
    if (m) name = decodeURIComponent(m[1]); else name = (${js(url)}.split('?')[0].split('/').pop() || name);
    return r.blob().then(function (blob) {
      if (blob.size > ${MAX_DOWNLOAD_BYTES}) throw new Error('too big');
      var reader = new FileReader();
      reader.onload = function () {
        window.ReactNativeWebView.postMessage(JSON.stringify({ type: 'download', name: name,
          mime: blob.type, data: String(reader.result).split(',')[1] || '' }));
      };
      reader.readAsDataURL(blob);
    });
  }).catch(function () {
    window.ReactNativeWebView.postMessage(JSON.stringify({ type: 'download-failed' }));
  });
})(); true;`;
}

function safeFileName(name: string): string {
  const cleaned = name.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^\.+/, "").slice(0, 80);
  return cleaned || "download";
}

export default function WebShell({ startPath, initialLink }: { startPath: string; initialLink: string | null }) {
  const webView = useRef<WebViewHandle>(null);
  const [source, setSource] = useState<Source>(() => {
    // Cold start from a notification tap or an app link: open that page first.
    const launch = Notifications.getLastNotificationResponse();
    const fromNotification = inAppPath(notificationUrl(launch), BASE_URL);
    if (launch) Notifications.clearLastNotificationResponse();
    return { uri: `${BASE_URL}${fromNotification ?? inAppPath(initialLink, BASE_URL) ?? startPath}` };
  });
  const [failed, setFailed] = useState(false);
  const [themeColor, setThemeColor] = useState(COLORS.primary);
  const [pushToken, setPushToken] = useState<string | undefined>();
  const canGoBack = useRef(false);
  const signingIn = useRef(false);
  const justSignedIn = useRef(false);

  const open = useCallback((path: string) => {
    setFailed(false);
    setSource({ uri: `${BASE_URL}${path}` });
  }, []);

  // The token is known up front when the phone already allows notifications.
  useEffect(() => {
    existingToken().then(setPushToken).catch(() => undefined);
  }, []);

  // Notification taps and app links (universal links / Android app links) open their page.
  useEffect(() => {
    const tapped = Notifications.addNotificationResponseReceivedListener((response) => {
      const path = inAppPath(notificationUrl(response), BASE_URL);
      if (path) open(path);
    });
    const linked = Linking.addEventListener("url", ({ url }) => {
      const path = inAppPath(url, BASE_URL);
      if (path) open(path);
    });
    return () => {
      tapped.remove();
      linked.remove();
    };
  }, [open]);

  // Android back button: back in the web view first.
  useEffect(() => {
    if (Platform.OS !== "android") return;
    const sub = BackHandler.addEventListener("hardwareBackPress", () => {
      if (canGoBack.current) {
        webView.current?.goBack();
        return true;
      }
      return false;
    });
    return () => sub.remove();
  }, []);

  const startSignIn = useCallback(async (provider: string | null, next: string | null) => {
    if (signingIn.current) return;
    signingIn.current = true;
    try {
      const exchange: ExchangeSource | null = await signIn(provider, next);
      if (exchange) {
        justSignedIn.current = true;
        setSource(exchange);
      }
    } finally {
      signingIn.current = false;
    }
  }, []);

  const handleUrl = useCallback(
    (url: string, isTopFrame = true): boolean => {
      const action = classify(url, BASE_URL, isTopFrame);
      switch (action.kind) {
        case "web":
          return true;
        case "login":
          startSignIn(action.provider, action.next);
          return false;
        case "wallet":
          // Safari's sheet shows "Add to Apple Wallet"; the link carries a short-lived token.
          WebBrowser.openBrowserAsync(url).catch(() => undefined);
          return false;
        case "external":
          Linking.openURL(url).catch(() => undefined);
          return false;
        default:
          return false;
      }
    },
    [startSignIn],
  );

  const onShouldStart = useCallback(
    (request: ShouldStartLoadRequest) => handleUrl(request.url, request.isTopFrame ?? true),
    [handleUrl],
  );

  const inject = useCallback((code: string) => webView.current?.injectJavaScript(code), []);

  const onLoadEnd = useCallback(async () => {
    if (!justSignedIn.current) return;
    justSignedIn.current = false;
    // Right after sign-in: register this phone for push (ask once if undecided).
    let token = pushToken ?? (await existingToken());
    if (!token && !(await pushAskedBefore())) {
      await markPushAsked();
      token = (await enablePush()).token;
    }
    if (token) {
      setPushToken(token);
      inject(`window.LLApp && (window.LLApp.pushToken = ${js(token)});
        window.LLNativePush && window.LLNativePush.register(${js(token)}); true;`);
    }
  }, [inject, pushToken]);

  const saveDownload = useCallback(async (name: string, mime: string, data: string) => {
    try {
      const file = new File(Paths.cache, safeFileName(name));
      if (file.exists) file.delete();
      file.create();
      file.write(data, { encoding: "base64" });
      await Sharing.shareAsync(file.uri, { mimeType: mime || undefined, dialogTitle: name });
    } catch {
      Alert.alert(t("downloadFailed"));
    }
  }, []);

  const onMessage = useCallback(
    async (event: WebViewMessageEvent) => {
      let message: Record<string, unknown>;
      try {
        message = JSON.parse(event.nativeEvent.data);
      } catch {
        return;
      }
      // Only our own pages may talk to the shell.
      if (inAppPath(event.nativeEvent.url, BASE_URL) === null) return;
      switch (message.type) {
        case "theme":
          if (typeof message.color === "string" && /^#[0-9a-fA-F]{6}$/.test(message.color)) setThemeColor(message.color);
          break;
        case "push:enable": {
          const answer = await enablePush();
          if (answer.token) setPushToken(answer.token);
          inject(`window.dispatchEvent(new CustomEvent('llapp:push', { detail: ${js(answer)} })); true;`);
          break;
        }
        case "download":
          if (typeof message.data === "string" && typeof message.name === "string") {
            await saveDownload(message.name, typeof message.mime === "string" ? message.mime : "", message.data);
          }
          break;
        case "download-failed":
          Alert.alert(t("downloadFailed"));
          break;
      }
    },
    [inject, saveDownload],
  );

  const onNavigation = useCallback((state: WebViewNavigation) => {
    canGoBack.current = state.canGoBack;
  }, []);

  const injected = useMemo(() => beforeContent(pushToken), [pushToken]);

  return (
    <SafeAreaView style={[styles.screen, { backgroundColor: themeColor }]} edges={["top", "left", "right"]}>
      <StatusBar style="light" />
      {failed ? (
        <View style={styles.offline}>
          <Text style={styles.offlineTitle}>{t("offlineTitle")}</Text>
          <Text style={styles.offlineLead}>{t("offlineLead")}</Text>
          <Pressable
            style={styles.button}
            accessibilityRole="button"
            onPress={() => {
              setFailed(false);
              webView.current?.reload();
            }}
          >
            <Text style={styles.buttonText}>{t("retry")}</Text>
          </Pressable>
        </View>
      ) : null}
      <Web
        ref={webView}
        style={[styles.web, failed && styles.hidden]}
        source={source}
        applicationNameForUserAgent={USER_AGENT_SUFFIX}
        injectedJavaScriptBeforeContentLoaded={injected}
        injectedJavaScript={AFTER_LOAD}
        onMessage={onMessage}
        onShouldStartLoadWithRequest={onShouldStart}
        onOpenWindow={(event: WebViewOpenWindowEvent) => {
          if (handleUrl(event.nativeEvent.targetUrl)) setSource({ uri: event.nativeEvent.targetUrl });
        }}
        onFileDownload={({ nativeEvent }: FileDownloadEvent) => {
          // iOS: attachments (CSV, PDF, ICS) are fetched in the page and shared from the phone.
          if (!handleUrl(nativeEvent.downloadUrl)) return;
          inject(fetchDownload(nativeEvent.downloadUrl));
        }}
        onNavigationStateChange={onNavigation}
        onLoadEnd={onLoadEnd}
        onError={() => setFailed(true)}
        onContentProcessDidTerminate={() => webView.current?.reload()}
        onRenderProcessGone={() => webView.current?.reload()}
        sharedCookiesEnabled
        domStorageEnabled
        javaScriptEnabled
        allowsBackForwardNavigationGestures
        pullToRefreshEnabled
        allowsInlineMediaPlayback
        setSupportMultipleWindows={false}
        mediaCapturePermissionGrantType="grantIfSameHostElsePrompt"
        allowFileAccess={false}
        originWhitelist={["https://*", "http://*", "about:*", "data:*", "blob:*"]}
        startInLoadingState
      />
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1 },
  web: { flex: 1, backgroundColor: COLORS.paper },
  hidden: { display: "none" },
  offline: { flex: 1, alignItems: "center", justifyContent: "center", padding: 24, gap: 12, backgroundColor: COLORS.paper },
  offlineTitle: { fontSize: 22, fontWeight: "700", color: COLORS.primary },
  offlineLead: { fontSize: 16, lineHeight: 22, color: COLORS.text, textAlign: "center" },
  button: { backgroundColor: COLORS.accent, paddingHorizontal: 20, paddingVertical: 12, borderRadius: 8 },
  buttonText: { fontSize: 16, fontWeight: "700", color: COLORS.primary },
});
