import * as Linking from "expo-linking";
import * as SplashScreen from "expo-splash-screen";
import React, { useEffect, useState } from "react";
import { SafeAreaProvider } from "react-native-safe-area-context";

import PubPicker from "./src/PubPicker";
import { loadHomePub, saveHomePub } from "./src/storage";
import WebShell from "./src/WebShell";

SplashScreen.preventAutoHideAsync().catch(() => undefined);

export default function App() {
  // undefined = still loading, null = first start, "" = no pub, else the pub's slug
  const [homePub, setHomePub] = useState<string | null | undefined>(undefined);
  const [firstStart, setFirstStart] = useState(false);
  const [initialLink, setInitialLink] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([loadHomePub(), Linking.getInitialURL()]).then(([slug, link]) => {
      setInitialLink(link);
      setHomePub(slug);
      SplashScreen.hideAsync().catch(() => undefined);
    });
  }, []);

  if (homePub === undefined) return null;

  // Opened through a link (QR poster, invitation): no picker, the link's page decides the pub.
  if (homePub === null && !initialLink) {
    return (
      <SafeAreaProvider>
        <PubPicker
          onPick={(slug) => {
            saveHomePub(slug);
            setFirstStart(true);
            setHomePub(slug);
          }}
        />
      </SafeAreaProvider>
    );
  }

  // ?pub= only on the first start: afterwards the session and the player's home pub
  // (profile setting) decide, so a change on the web is not undone by the app.
  const startPath = firstStart && homePub ? `/?pub=${encodeURIComponent(homePub)}` : "/";
  return (
    <SafeAreaProvider>
      <WebShell startPath={startPath} initialLink={initialLink} />
    </SafeAreaProvider>
  );
}
