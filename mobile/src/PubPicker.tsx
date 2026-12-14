/** First start: "Where do you play?" The app then shows that pub's look (white label). */
import React, { useCallback, useEffect, useMemo, useState } from "react";
import { ActivityIndicator, FlatList, Image, Pressable, StyleSheet, Text, TextInput, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";

import { BASE_URL, COLORS, t } from "./config";

type Pub = { slug: string; name: string; appName: string; city: string; themeColor: string; icon: string | null };

export default function PubPicker({ onPick }: { onPick: (slug: string) => void }) {
  const [pubs, setPubs] = useState<Pub[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [query, setQuery] = useState("");

  const load = useCallback(() => {
    fetch(`${BASE_URL}/mobile/pubs`)
      .then((response) => response.json() as Promise<{ pubs?: Pub[] }>)
      .then((data) => setPubs(Array.isArray(data.pubs) ? data.pubs : []))
      .catch(() => setFailed(true));
  }, []);

  useEffect(load, [load]);

  const retry = () => {
    setFailed(false);
    load();
  };

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!pubs || !q) return pubs ?? [];
    return pubs.filter((pub) => `${pub.name} ${pub.appName} ${pub.city}`.toLowerCase().includes(q));
  }, [pubs, query]);

  return (
    <SafeAreaView style={styles.screen}>
      <View style={styles.head}>
        <Image source={require("../assets/splash-icon.png")} style={styles.logo} accessibilityIgnoresInvertColors />
        <Text style={styles.title} accessibilityRole="header">{t("pickTitle")}</Text>
        <Text style={styles.lead}>{t("pickLead")}</Text>
        <TextInput
          style={styles.search}
          placeholder={t("search")}
          placeholderTextColor={COLORS.muted}
          value={query}
          onChangeText={setQuery}
          autoCorrect={false}
          clearButtonMode="while-editing"
        />
      </View>
      {failed ? (
        <View style={styles.center}>
          <Text style={styles.lead}>{t("offlineLead")}</Text>
          <Pressable style={styles.button} onPress={retry} accessibilityRole="button">
            <Text style={styles.buttonText}>{t("retry")}</Text>
          </Pressable>
        </View>
      ) : pubs === null ? (
        <View style={styles.center}>
          <ActivityIndicator color={COLORS.primary} />
          <Text style={styles.lead}>{t("loading")}</Text>
        </View>
      ) : (
        <FlatList
          data={shown}
          keyExtractor={(pub) => pub.slug}
          keyboardShouldPersistTaps="handled"
          ListEmptyComponent={<Text style={[styles.lead, styles.empty]}>{t("noPubs")}</Text>}
          renderItem={({ item }) => (
            <Pressable
              style={({ pressed }) => [styles.row, pressed && styles.pressed]}
              onPress={() => onPick(item.slug)}
              accessibilityRole="button"
              accessibilityLabel={item.city ? `${item.name}, ${item.city}` : item.name}
            >
              {item.icon ? (
                <Image source={{ uri: `${BASE_URL}${item.icon}` }} style={styles.icon} />
              ) : (
                <View style={[styles.icon, { backgroundColor: item.themeColor }]} />
              )}
              <View style={styles.rowText}>
                <Text style={styles.name}>{item.name}</Text>
                {item.city ? <Text style={styles.city}>{item.city}</Text> : null}
              </View>
            </Pressable>
          )}
        />
      )}
      <Pressable style={styles.skip} onPress={() => onPick("")} accessibilityRole="button">
        <Text style={styles.skipText}>{t("skip")}</Text>
      </Pressable>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: COLORS.paper },
  head: { paddingHorizontal: 24, paddingTop: 16, paddingBottom: 8 },
  logo: { width: 56, height: 56, borderRadius: 12, marginBottom: 12 },
  title: { fontSize: 28, fontWeight: "700", color: COLORS.primary, marginBottom: 6 },
  lead: { fontSize: 16, lineHeight: 22, color: COLORS.text, marginBottom: 12 },
  search: {
    borderWidth: 1, borderColor: "#d9d2bf", borderRadius: 10, paddingHorizontal: 14, paddingVertical: 12,
    fontSize: 16, backgroundColor: "#fff", color: COLORS.text,
  },
  center: { flex: 1, alignItems: "center", justifyContent: "center", padding: 24, gap: 12 },
  row: { flexDirection: "row", alignItems: "center", paddingHorizontal: 24, paddingVertical: 12, gap: 14 },
  pressed: { backgroundColor: "#f3ead2" },
  icon: { width: 48, height: 48, borderRadius: 10 },
  rowText: { flex: 1 },
  name: { fontSize: 17, fontWeight: "600", color: COLORS.text },
  city: { fontSize: 14, color: COLORS.muted },
  empty: { paddingHorizontal: 24 },
  button: { backgroundColor: COLORS.accent, paddingHorizontal: 20, paddingVertical: 12, borderRadius: 8 },
  buttonText: { fontSize: 16, fontWeight: "700", color: COLORS.primary },
  skip: { alignItems: "center", paddingVertical: 16 },
  skipText: { fontSize: 16, color: COLORS.primary, textDecorationLine: "underline" },
});
