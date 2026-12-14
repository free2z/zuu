import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

/// #945 - the property is inverted, not deleted.
///
/// This file used to pin CAMERA/RECORD_AUDIO/MODIFY_AUDIO_SETTINGS and the
/// exact livestreaming usage copy, so that losing them was a red build. That
/// was right while ZUULI could stream. #904 phase 4 (#943) deleted
/// `features/live` and the RealtimeKit dependency and narrowed the CSP so the
/// WebView cannot reach a streaming origin, which left the process that holds
/// the master seed asking the OS for capture hardware it cannot use - free
/// surface under #367, and a store-review question with no answer.
///
/// So the same shape is asserted against the reduced set: an exact,
/// non-duplicated Android permission set, and Apple manifests that declare no
/// capture usage description anywhere. The parser self-tests below are kept
/// verbatim, because a permission audit that cannot see a permission would
/// pass this file no matter what shipped.
const FORBIDDEN_ANDROID_PERMISSIONS = [
  "android.permission.CAMERA",
  "android.permission.RECORD_AUDIO",
  "android.permission.MODIFY_AUDIO_SETTINGS",
];

const CAPTURE_USAGE_KEYS = [
  "NSCameraUsageDescription",
  "NSMicrophoneUsageDescription",
];

function read(path) {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

function occurrences(source, literal) {
  return source.split(literal).length - 1;
}

function xmlTags(source) {
  const withoutComments = source.replace(/<!--[\s\S]*?-->/g, "");
  const tags = [];
  for (let start = withoutComments.indexOf("<"); start >= 0;) {
    let quote = null;
    let end = start + 1;
    for (; end < withoutComments.length; end += 1) {
      const character = withoutComments[end];
      if (quote !== null) {
        if (character === quote) quote = null;
      } else if (character === '"' || character === "'") {
        quote = character;
      } else if (character === ">") {
        break;
      }
    }
    assert.ok(end < withoutComments.length, "Android manifest contains an unterminated XML tag");
    tags.push(withoutComments.slice(start + 1, end).trim());
    start = withoutComments.indexOf("<", end + 1);
  }
  return tags;
}

// A `tools:node="remove"` element is a manifest-merge instruction that strips a
// library's declaration (#958), not a grant. Anything else, including another
// `tools:node` value, still counts as a permission this manifest asks for.
function isMergeRemoval(tag) {
  const nodes = [...tag.matchAll(/(?:^|\s)tools:node\s*=\s*(?:"([^"]*)"|'([^']*)')/g)];
  assert.ok(nodes.length <= 1, "an element carries more than one tools:node attribute");
  return nodes.length === 1 && (nodes[0][1] ?? nodes[0][2]) === "remove";
}

function androidPermissionNames(manifest, { removals = false } = {}) {
  const permissions = [];
  for (const tag of xmlTags(manifest)) {
    if (tag.startsWith("/") || tag.startsWith("!") || tag.startsWith("?")) continue;
    const name = tag.match(/^([^\s/>]+)/)?.[1] ?? "";
    if (!name.startsWith("uses-permission")) continue;
    assert.ok(
      name === "uses-permission" || name === "uses-permission-sdk-23",
      `unrecognized Android permission element <${name}>`,
    );
    const attributes = [...tag.matchAll(
      /(?:^|\s)android:name\s*=\s*(?:"([^"]*)"|'([^']*)')/g,
    )];
    assert.equal(
      attributes.length,
      1,
      `<${name}> must carry exactly one quoted android:name attribute`,
    );
    if (isMergeRemoval(tag) !== removals) continue;
    permissions.push(attributes[0][1] ?? attributes[0][2]);
  }
  return permissions;
}

const EXPECTED_ANDROID_PERMISSIONS = ["android.permission.INTERNET"];

// Library-declared permissions this manifest strips at merge time (#958).
const EXPECTED_ANDROID_REMOVALS = ["android.permission.USE_FINGERPRINT"];

// Sorted exactly as the packaging job sorts the merged <uses-permission> names.
const REVIEWED_MERGED_ALLOWLIST = [
  "android.permission.ACCESS_NETWORK_STATE",
  "android.permission.INTERNET",
  "android.permission.POST_NOTIFICATIONS",
  "android.permission.USE_BIOMETRIC",
  "android.permission.WAKE_LOCK",
  "cash.free2z.zuuli.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION",
  "com.google.android.c2dm.permission.RECEIVE",
].join(",");

test("Android permissions are an exact, non-duplicated set with no capture grant", () => {
  const manifest = read("../src-tauri/gen/android/app/src/main/AndroidManifest.xml");
  assert.deepEqual(androidPermissionNames(manifest), EXPECTED_ANDROID_PERMISSIONS);

  // Stated by name as well, so the failure says which dead grant came back
  // rather than only that two arrays differ. `includes` on the raw source also
  // catches a grant hiding somewhere the element parser would not reach.
  for (const permission of FORBIDDEN_ANDROID_PERMISSIONS) {
    assert.ok(
      !manifest.includes(permission),
      `${permission} is for a surface ZUULI no longer has (#945)`,
    );
  }
});

test("Android strips only androidx.biometric's vestigial USE_FINGERPRINT (#958)", () => {
  const manifest = read("../src-tauri/gen/android/app/src/main/AndroidManifest.xml");
  assert.match(
    manifest,
    /<manifest\b[^>]*\sxmlns:tools="http:\/\/schemas\.android\.com\/tools"/,
    "tools:node needs the tools namespace on <manifest>",
  );
  assert.deepEqual(androidPermissionNames(manifest, { removals: true }), EXPECTED_ANDROID_REMOVALS);
  const allowed = REVIEWED_MERGED_ALLOWLIST.split(",");
  for (const removed of EXPECTED_ANDROID_REMOVALS) {
    assert.ok(!allowed.includes(removed), `${removed} is stripped, so the merged allowlist must not admit it`);
  }
  // The seed unlock authenticates a BiometricPrompt.CryptoObject; stripping
  // USE_BIOMETRIC would lock users out of their own seed.
  assert.ok(allowed.includes("android.permission.USE_BIOMETRIC"));
  assert.ok(!androidPermissionNames(manifest, { removals: true }).includes("android.permission.USE_BIOMETRIC"));
  const plugin = androidPermissionNames(read(
    "../../plugins/tauri-plugin-zcash/android/src/main/AndroidManifest.xml",
  ));
  assert.deepEqual(plugin, ["android.permission.USE_BIOMETRIC"]);
});

test("Android permission audit counts only tools:node=\"remove\" as a non-grant", () => {
  const manifest = read("../src-tauri/gen/android/app/src/main/AndroidManifest.xml");
  const replaced = manifest.replace(
    "</manifest>",
    `  <uses-permission android:name="android.permission.CAMERA" tools:node="replace" />\n</manifest>`,
  );
  assert.deepEqual(androidPermissionNames(replaced), [
    ...EXPECTED_ANDROID_PERMISSIONS,
    "android.permission.CAMERA",
  ]);
  const doubled = manifest.replace(
    "</manifest>",
    `  <uses-permission android:name="android.permission.CAMERA" tools:node="remove" tools:node="merge" />\n</manifest>`,
  );
  assert.throws(() => androidPermissionNames(doubled), /more than one tools:node/);
});

test("packaging and release allow the same reviewed merged notification permissions", () => {
  const plugin = androidPermissionNames(read(
    "../../plugins/tauri-plugin-notify/android/src/main/AndroidManifest.xml",
  ));
  assert.deepEqual(plugin, ["android.permission.POST_NOTIFICATIONS"]);
  for (const workflow of ["zuuli-packaging.yml", "zuuli-release.yml"]) {
    const source = read(`../../../.github/workflows/${workflow}`);
    const allowlists = [...source.matchAll(/^[ \t]*allowlist=(.+)$/gm)].map((match) => match[1]);
    assert.deepEqual(allowlists, [REVIEWED_MERGED_ALLOWLIST], workflow);
  }
  for (const permission of plugin) {
    assert.ok(
      REVIEWED_MERGED_ALLOWLIST.split(",").includes(permission),
      `${permission} is declared by the notify plugin and missing from the merged allowlist`,
    );
  }
});

test("Android permission audit sees attributes and non-self-closing elements", () => {
  const manifest = read("../src-tauri/gen/android/app/src/main/AndroidManifest.xml");
  const expanded = manifest.replace(
    "</manifest>",
    `  <uses-permission android:maxSdkVersion="34" android:name="android.permission.ACCESS_FINE_LOCATION"></uses-permission>\n</manifest>`,
  );
  assert.deepEqual(androidPermissionNames(expanded), [
    ...EXPECTED_ANDROID_PERMISSIONS,
    "android.permission.ACCESS_FINE_LOCATION",
  ]);
  assert.notDeepEqual(androidPermissionNames(expanded), EXPECTED_ANDROID_PERMISSIONS);
});

test("Android permission audit sees sdk-23 authority and rejects unknown forms", () => {
  const manifest = read("../src-tauri/gen/android/app/src/main/AndroidManifest.xml");
  const sdk23 = manifest.replace(
    "</manifest>",
    `  <uses-permission-sdk-23 android:name='android.permission.BLUETOOTH_CONNECT' />\n</manifest>`,
  );
  assert.deepEqual(androidPermissionNames(sdk23), [
    ...EXPECTED_ANDROID_PERMISSIONS,
    "android.permission.BLUETOOTH_CONNECT",
  ]);
  assert.notDeepEqual(androidPermissionNames(sdk23), EXPECTED_ANDROID_PERMISSIONS);

  const unknown = manifest.replace(
    "</manifest>",
    `  <uses-permission-sdk-99 android:name="android.permission.CAMERA" />\n</manifest>`,
  );
  assert.throws(
    () => androidPermissionNames(unknown),
    /unrecognized Android permission element/,
  );
});

test("Apple source, generated plist, and project generator declare no capture usage", () => {
  const macos = read("../src-tauri/Info.macos.plist");
  const source = read("../src-tauri/Info.ios.plist");
  const generated = read("../src-tauri/gen/apple/zuuli_iOS/Info.plist");
  const project = read("../src-tauri/gen/apple/project.yml");

  const surfaces = [
    ["Info.macos.plist", macos],
    ["Info.ios.plist", source],
    ["generated Info.plist", generated],
    // `Info.ios.plist` is the regeneration source of truth and `project.yml`
    // is what XcodeGen writes the generated plist from, so all three Apple
    // inputs are covered; dropping only one of them regenerates the key back.
    ["generated project.yml", project],
  ];

  for (const [name, contents] of surfaces) {
    for (const key of CAPTURE_USAGE_KEYS) {
      assert.equal(
        occurrences(contents, key),
        0,
        `${name} must declare no ${key} (#945)`,
      );
    }
  }

  // The positive control. Every assertion above passes against an empty or
  // mis-pathed file, so prove each surface is the one that carries Apple
  // usage/identity declarations at all.
  assert.equal(occurrences(source, "<key>NSFaceIDUsageDescription</key>"), 1);
  assert.equal(occurrences(generated, "<key>NSFaceIDUsageDescription</key>"), 1);
  assert.equal(occurrences(source, "<string>remote-notification</string>"), 1);
  assert.equal(occurrences(generated, "<key>UIBackgroundModes</key>"), 1);
  assert.equal(occurrences(generated, "<string>remote-notification</string>"), 1);
  assert.equal(occurrences(project, "NSFaceIDUsageDescription: "), 1);
  assert.equal(occurrences(macos, '<plist version="1.0">'), 1);
});

// Phone-replacement backup invariants (#1020).
import { DOMParser } from 'linkedom';

const phoneBackupDomains = ['root', 'file', 'database', 'sharedpref', 'external', 'device_root', 'device_file', 'device_database', 'device_sharedpref'];
const parsePhoneBackup = (source) => new DOMParser().parseFromString(source, 'text/xml');
function verifyPhoneBackup(source, modern) {
  const doc = parsePhoneBackup(source);
  for (const scope of modern ? ['cloud-backup', 'device-transfer'] : ['full-backup-content']) {
    const lanes = [...doc.getElementsByTagName(scope)];
    assert.equal(lanes.length, 1, scope);
    assert.equal(lanes[0].getElementsByTagName('include').length, 0);
    const exclusions = [...lanes[0].getElementsByTagName('exclude')];
    assert.deepEqual(exclusions.map((e) => [e.getAttribute('domain'), e.getAttribute('path')]).sort(), phoneBackupDomains.map((d) => [d, '.']).sort());
  }
}
for (const app of ['zuuli', 'free2z', 'e2e2z']) {
  test(`${app}: every cloud and device-transfer domain excludes custody, databases and WebView state`, () => {
    const root = new URL(`../../${app}/src-tauri/gen/android/app/src/main/`, import.meta.url);
    const manifest = parsePhoneBackup(readFileSync(new URL('AndroidManifest.xml', root), 'utf8')).getElementsByTagName('application')[0];
    assert.equal(manifest.getAttribute('android:allowBackup'), 'false');
    assert.equal(manifest.getAttribute('android:dataExtractionRules'), '@xml/data_extraction_rules');
    assert.equal(manifest.getAttribute('android:fullBackupContent'), '@xml/backup_rules');
    const modern = readFileSync(new URL('res/xml/data_extraction_rules.xml', root), 'utf8');
    const legacy = readFileSync(new URL('res/xml/backup_rules.xml', root), 'utf8');
    verifyPhoneBackup(modern, true); verifyPhoneBackup(legacy, false);
    for (const domain of phoneBackupDomains) {
      // A weakened domain in either modern lane, or the legacy format, must fail.
      for (const source of [modern, legacy]) {
        assert.throws(() => verifyPhoneBackup(source.replace(`<exclude domain="${domain}" path="." />`, ''), source === modern));
      }
    }
    assert.throws(() => verifyPhoneBackup(modern.replace('<device-transfer>', '<device-transfer><include domain="file" path="."/>'), true));
  });
}
