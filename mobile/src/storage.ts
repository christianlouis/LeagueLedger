import AsyncStorage from "@react-native-async-storage/async-storage";

const PUB_KEY = "ll.homePub"; // slug, "" = no pub
const PUSH_ASKED_KEY = "ll.pushAsked";

/** null = first start (show the picker), "" = continue without a pub. */
export async function loadHomePub(): Promise<string | null> {
  try {
    return await AsyncStorage.getItem(PUB_KEY);
  } catch {
    return null;
  }
}

export async function saveHomePub(slug: string): Promise<void> {
  try {
    await AsyncStorage.setItem(PUB_KEY, slug);
  } catch {
    // the picker just shows again next time
  }
}

export async function pushAskedBefore(): Promise<boolean> {
  try {
    return (await AsyncStorage.getItem(PUSH_ASKED_KEY)) === "1";
  } catch {
    return true;
  }
}

export async function markPushAsked(): Promise<void> {
  try {
    await AsyncStorage.setItem(PUSH_ASKED_KEY, "1");
  } catch {
    // asked again next time, harmless
  }
}
