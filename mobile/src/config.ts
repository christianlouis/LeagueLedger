import Constants from "expo-constants";
import { getLocales } from "expo-localization";
import { Platform } from "react-native";

/** The web app the shell shows. app.json -> extra.baseUrl (staging builds can point elsewhere). */
export const BASE_URL: string =
  (Constants.expoConfig?.extra?.baseUrl as string | undefined)?.replace(/\/+$/, "") ?? "https://app.leagueledger.net";

export const APP_VERSION: string = Constants.expoConfig?.version ?? "1.0.0";

/** Appended to the web view's user agent; the web app (pwa.js, app-nav.js) recognises the app by it. */
export const USER_AGENT_SUFFIX = `LeagueLedgerApp/${APP_VERSION}`;

export const PLATFORM = Platform.OS === "ios" ? "ios" : "android";

/** LeagueLedger's own look (app/tenant.py defaults), used only before a pub is chosen. */
export const COLORS = { primary: "#123c30", accent: "#f5c067", paper: "#fef4e0", text: "#1d1d1b", muted: "#5b5b55" };

const german = (getLocales()[0]?.languageCode ?? "de") !== "en";

const TEXTS = {
  pickTitle: ["Wo spielst Du?", "Where do you play?"],
  pickLead: [
    "Such Deinen Pub aus. Die App zeigt sich dann in seinem Look, mit seiner Liga und seinen Quizabenden.",
    "Pick your pub. The app then shows its look, its league and its quiz nights.",
  ],
  search: ["Pub oder Stadt suchen", "Search pub or town"],
  skip: ["Weiter ohne Pub", "Continue without a pub"],
  loading: ["Lade Pubs …", "Loading pubs …"],
  offlineTitle: ["Keine Verbindung", "No connection"],
  offlineLead: [
    "LeagueLedger braucht Internet. Prüf WLAN oder mobile Daten und versuch es noch einmal.",
    "LeagueLedger needs the internet. Check Wi-Fi or mobile data and try again.",
  ],
  retry: ["Nochmal versuchen", "Try again"],
  noPubs: ["Kein Pub gefunden.", "No pub found."],
  downloadFailed: ["Die Datei ließ sich nicht öffnen.", "The file could not be opened."],
} as const;

export function t(key: keyof typeof TEXTS): string {
  return TEXTS[key][german ? 0 : 1];
}
