/**
 * Push through Expo (APNs/FCM). The web view registers the token for the
 * signed-in user (static/js/pwa.js -> POST /mobile/push); tapping a
 * notification opens its page in the web view.
 */
import Constants from "expo-constants";
import * as Device from "expo-device";
import * as Notifications from "expo-notifications";
import { Platform } from "react-native";

import { COLORS } from "./config";

Notifications.setNotificationHandler({
  handleNotification: async () => ({
    shouldPlaySound: true,
    shouldSetBadge: false,
    shouldShowBanner: true,
    shouldShowList: true,
  }),
});

export type PushAnswer = { status: "granted" | "denied" | "unavailable"; token?: string };

async function ensureChannel(): Promise<void> {
  if (Platform.OS !== "android") return;
  await Notifications.setNotificationChannelAsync("default", {
    name: "LeagueLedger",
    // eslint-disable-next-line import/namespace
    importance: Notifications.AndroidImportance.HIGH,
    lightColor: COLORS.primary,
  });
}

async function token(): Promise<string | undefined> {
  const projectId = Constants.expoConfig?.extra?.eas?.projectId ?? Constants.easConfig?.projectId;
  try {
    const data = await Notifications.getExpoPushTokenAsync(projectId ? { projectId } : undefined);
    return data.data;
  } catch {
    return undefined;
  }
}

/** The token if the phone already allows notifications, without asking. */
export async function existingToken(): Promise<string | undefined> {
  if (!Device.isDevice) return undefined;
  const { status } = await Notifications.getPermissionsAsync();
  if (status !== "granted") return undefined;
  await ensureChannel();
  return token();
}

/** Ask (if not decided yet) and return the token. */
export async function enablePush(): Promise<PushAnswer> {
  if (!Device.isDevice) return { status: "unavailable" };
  await ensureChannel();
  let { status } = await Notifications.getPermissionsAsync();
  if (status !== "granted") status = (await Notifications.requestPermissionsAsync()).status;
  if (status !== "granted") return { status: "denied" };
  const value = await token();
  return value ? { status: "granted", token: value } : { status: "unavailable" };
}

/** The page a notification points to (server sends data.url, a path on our site). */
export function notificationUrl(response: Notifications.NotificationResponse | null): string | null {
  const data = response?.notification.request.content.data as Record<string, unknown> | undefined;
  return typeof data?.url === "string" ? data.url : null;
}
