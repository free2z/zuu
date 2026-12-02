#!/usr/bin/env node

import { readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { isDeepStrictEqual } from "node:util";

const appDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const teamId = "F9AV5HKF6N";
const profileUuid = "826be5cd-74cc-4462-8e6f-41c5267c91ae";
const profileName = "ZUULI App Store CI";
const distributionIdentity = `Apple Distribution: Corpora Inc (${teamId})`;
const appBundleSetting = "PRODUCT_BUNDLE_IDENTIFIER = cash.free2z.zuuli;";
const exemptEncryptionDeclaration = [
  "\t<key>ITSAppUsesNonExemptEncryption</key>",
  "\t<false/>",
].join("\n");
// tauri-plugin-deep-link names each URL type with the bundle identifier and
// custom scheme. Keep the generated name distinct from the scheme itself.
const canonicalUrlTypeDictionary = [
  "\t\t<dict>",
  "\t\t\t<key>CFBundleURLName</key>",
  "\t\t\t<string>$(PRODUCT_BUNDLE_IDENTIFIER).cash.free2z.zuuli</string>",
  "\t\t\t<key>CFBundleURLSchemes</key>",
  "\t\t\t<array>",
  "\t\t\t\t<string>cash.free2z.zuuli</string>",
  "\t\t\t</array>",
  "\t\t</dict>",
].join("\n");
const reversedUrlTypeDictionary = [
  "\t\t<dict>",
  "\t\t\t<key>CFBundleURLSchemes</key>",
  "\t\t\t<array>",
  "\t\t\t\t<string>cash.free2z.zuuli</string>",
  "\t\t\t</array>",
  "\t\t\t<key>CFBundleURLName</key>",
  "\t\t\t<string>$(PRODUCT_BUNDLE_IDENTIFIER).cash.free2z.zuuli</string>",
  "\t\t</dict>",
].join("\n");
const urlType = (dictionaries) =>
  [
    "\t<key>CFBundleURLTypes</key>",
    "\t<array>",
    ...dictionaries,
    "\t</array>",
  ].join("\n");
const canonicalUrlType = urlType([canonicalUrlTypeDictionary]);
const reversedUrlType = urlType([reversedUrlTypeDictionary]);
// The deep-link plugin generates one iOS URL-type dictionary per mobile route.
// OAuth and checkout have different Android host/path filters but share the
// single iOS scheme, so a build deterministically emits two identical entries.
// Keep one canonical entry in source control and collapse only that exact
// generated shape after a build. Any extra/different scheme still fails closed.
const generatedDuplicateCanonicalUrlType = urlType([
  canonicalUrlTypeDictionary,
  canonicalUrlTypeDictionary,
]);
const generatedDuplicateReversedUrlType = urlType([
  reversedUrlTypeDictionary,
  reversedUrlTypeDictionary,
]);
const expectedDuplicateGeneratingMobileRoutes = [
  {
    scheme: ["cash.free2z.zuuli"],
    host: "oauth",
    path: ["/callback"],
    appLink: false,
  },
  {
    scheme: ["cash.free2z.zuuli"],
    host: "checkout",
    path: ["/return"],
    appLink: false,
  },
  // The verified App Link / Universal Link (#461). It is part of this exact-match
  // pin because the pin is exact -- but it contributes NO iOS URL type, so the
  // generated duplicate count above stays two. The plugin's build script filters
  // `!is_app_link()` before writing `CFBundleURLTypes`: an https route is claimed
  // by `com.apple.developer.associated-domains` plus the server's
  // `apple-app-site-association`, never by a URL type. Listing it here rather
  // than ignoring it is what makes a change to the host or the bridge prefix a
  // red build; `wallet/zuuli/scripts/app-link-association.mjs` asserts the same
  // values across all three apps at once.
  {
    scheme: ["https"],
    host: "free2z.com",
    pathPrefix: ["/bridge/zuuli/"],
    appLink: true,
  },
];

function configuredRoutesGenerateKnownDuplicate() {
  const config = JSON.parse(
    readFileSync(resolve(appDir, "src-tauri/tauri.conf.json"), "utf8"),
  );
  return isDeepStrictEqual(
    config?.plugins?.["deep-link"]?.mobile,
    expectedDuplicateGeneratingMobileRoutes,
  );
}

function occurrenceCount(contents, value) {
  return contents.split(value).length - 1;
}

function normalizeBuildSetting(contents, name, value, expectedCount) {
  const canonical = `${name} = ${value};`;
  const generated = `${name} = "${value}";`;
  const count =
    occurrenceCount(contents, canonical) + occurrenceCount(contents, generated);
  if (count !== expectedCount) {
    throw new Error(
      `refusing to normalize ${name}: expected ${expectedCount} known values, found ${count}`,
    );
  }
  return contents.replaceAll(generated, canonical);
}

function settingLine(key, value) {
  return `\t\t\t\t${key} = ${value};`;
}

function settingIndex(lines, key) {
  const prefix = `${key} = `;
  const matches = [];
  for (let index = 0; index < lines.length; index += 1) {
    if (lines[index].trimStart().startsWith(prefix)) matches.push(index);
  }
  if (matches.length !== 1) {
    throw new Error(
      `expected exactly one ${key} setting, found ${matches.length}`,
    );
  }
  return matches[0];
}

function replaceSetting(lines, key, expectedValue, replacementValue) {
  const index = settingIndex(lines, key);
  const expected = settingLine(key, expectedValue);
  if (lines[index] !== expected) {
    throw new Error(
      `refusing to normalize ${key}: expected ${JSON.stringify(expected)}, found ${JSON.stringify(lines[index])}`,
    );
  }
  if (replacementValue === null) lines.splice(index, 1);
  else lines[index] = settingLine(key, replacementValue);
}

function replaceKnownSetting(lines, key, expectedValues, replacementValue) {
  const index = settingIndex(lines, key);
  const expected = expectedValues.map((value) => settingLine(key, value));
  if (!expected.includes(lines[index])) {
    throw new Error(
      `refusing to normalize ${key}: expected one of ${JSON.stringify(expected)}, found ${JSON.stringify(lines[index])}`,
    );
  }
  if (replacementValue === null) lines.splice(index, 1);
  else lines[index] = settingLine(key, replacementValue);
}

function insertSettingAfter(lines, afterKey, key, value) {
  if (lines.some((line) => line.trimStart().startsWith(`${key} = `))) {
    throw new Error(`refusing to prepare duplicate ${key} setting`);
  }
  lines.splice(settingIndex(lines, afterKey) + 1, 0, settingLine(key, value));
}

function transformAppConfigurations(contents, transform) {
  const configurationPattern =
    /(\t\t[0-9A-F]+ \/\* (debug|release) \*\/ = \{\n\t\t\tisa = XCBuildConfiguration;\n\t\t\tbuildSettings = \{\n)([\s\S]*?)(\n\t\t\t\};\n\t\t\tname = (debug|release);\n\t\t\};)/g;
  let appConfigurationCount = 0;
  const transformed = contents.replace(
    configurationPattern,
    (block, prefix, headerName, body, suffix, footerName) => {
      if (headerName !== footerName) {
        throw new Error(
          `Xcode configuration name mismatch: ${headerName} != ${footerName}`,
        );
      }
      if (!body.includes(appBundleSetting)) return block;
      appConfigurationCount += 1;
      return `${prefix}${transform(body, headerName)}${suffix}`;
    },
  );
  if (appConfigurationCount !== 2) {
    throw new Error(
      `expected two ZUULI app build configurations, found ${appConfigurationCount}`,
    );
  }
  return transformed;
}

function normalizeAppSigning(body, configuration) {
  const lines = body.split("\n");
  const sdkIdentity = '"CODE_SIGN_IDENTITY[sdk=iphoneos*]"';
  const sdkTeam = '"DEVELOPMENT_TEAM[sdk=iphoneos*]"';
  const sdkProfile = '"PROVISIONING_PROFILE_SPECIFIER[sdk=iphoneos*]"';
  const hasPreparedSigning = lines.some((line) =>
    line.trimStart().startsWith(`${sdkIdentity} = `),
  );

  if (hasPreparedSigning) {
    replaceSetting(
      lines,
      "CODE_SIGN_IDENTITY",
      configuration === "debug"
        ? '"Apple Development"'
        : `"${distributionIdentity}"`,
      configuration === "debug"
        ? '"Apple Development"'
        : '"Apple Distribution"',
    );
    replaceSetting(
      lines,
      sdkIdentity,
      configuration === "debug"
        ? '"Apple Development"'
        : `"${distributionIdentity}"`,
      null,
    );
    replaceKnownSetting(
      lines,
      "CODE_SIGN_STYLE",
      configuration === "debug" ? ["Automatic", "Manual"] : ["Manual"],
      configuration === "debug" ? "Automatic" : "Manual",
    );
    replaceSetting(lines, "DEVELOPMENT_TEAM", teamId, teamId);
    replaceSetting(lines, sdkTeam, teamId, null);
    const preparedProfile =
      configuration === "debug" ? '""' : `"${profileName}"`;
    replaceKnownSetting(
      lines,
      "PROVISIONING_PROFILE_SPECIFIER",
      [preparedProfile, `"${profileUuid}"`],
      configuration === "debug" ? null : `"${profileName}"`,
    );
    replaceKnownSetting(
      lines,
      sdkProfile,
      [preparedProfile, `"${profileUuid}"`],
      null,
    );
  }

  return lines.join("\n");
}

function prepareAppSigning(body, configuration) {
  const lines = body.split("\n");
  const canonicalIdentity =
    configuration === "debug" ? '"Apple Development"' : '"Apple Distribution"';
  const identity =
    configuration === "debug"
      ? '"Apple Development"'
      : `"${distributionIdentity}"`;
  const profile = configuration === "debug" ? '""' : `"${profileName}"`;
  replaceSetting(lines, "CODE_SIGN_IDENTITY", canonicalIdentity, identity);
  replaceSetting(
    lines,
    "CODE_SIGN_STYLE",
    configuration === "debug" ? "Automatic" : "Manual",
    configuration === "debug" ? "Automatic" : "Manual",
  );
  replaceSetting(lines, "DEVELOPMENT_TEAM", teamId, teamId);
  insertSettingAfter(
    lines,
    "CODE_SIGN_IDENTITY",
    '"CODE_SIGN_IDENTITY[sdk=iphoneos*]"',
    identity,
  );
  insertSettingAfter(
    lines,
    "DEVELOPMENT_TEAM",
    '"DEVELOPMENT_TEAM[sdk=iphoneos*]"',
    teamId,
  );
  if (configuration === "debug") {
    insertSettingAfter(
      lines,
      "PRODUCT_NAME",
      "PROVISIONING_PROFILE_SPECIFIER",
      profile,
    );
  } else {
    replaceSetting(lines, "PROVISIONING_PROFILE_SPECIFIER", profile, profile);
  }
  insertSettingAfter(
    lines,
    "PROVISIONING_PROFILE_SPECIFIER",
    '"PROVISIONING_PROFILE_SPECIFIER[sdk=iphoneos*]"',
    profile,
  );
  return lines.join("\n");
}

function normalizeProject(contents) {
  let normalized = normalizeBuildSetting(
    contents,
    "DEVELOPMENT_TEAM",
    "F9AV5HKF6N",
    2,
  );
  normalized = normalizeBuildSetting(normalized, "PRODUCT_NAME", "ZUULI", 2);
  return transformAppConfigurations(normalized, normalizeAppSigning);
}

function prepareManualSigningProject(contents) {
  return transformAppConfigurations(
    normalizeProject(contents),
    prepareAppSigning,
  );
}

function normalizePlist(contents, label) {
  if (!contents.trimEnd().endsWith("</plist>")) {
    throw new Error(
      `refusing to normalize ${label}: plist terminator is missing`,
    );
  }
  return contents.endsWith("\n") ? contents : `${contents}\n`;
}

function normalizeInfoPlist(contents, label) {
  const normalized = normalizePlist(contents, label);
  const urlTypeKeyCount = occurrenceCount(
    normalized,
    "<key>CFBundleURLTypes</key>",
  );
  if (urlTypeKeyCount !== 1) {
    throw new Error(
      `refusing to normalize ${label}: expected exactly one CFBundleURLTypes key, found ${urlTypeKeyCount}`,
    );
  }
  const encryptionKeyCount = occurrenceCount(
    normalized,
    "<key>ITSAppUsesNonExemptEncryption</key>",
  );
  const exemptDeclarationCount = occurrenceCount(
    normalized,
    exemptEncryptionDeclaration,
  );
  if (encryptionKeyCount !== 1 || exemptDeclarationCount !== 1) {
    throw new Error(
      `refusing to normalize ${label}: expected exactly one canonical exempt-encryption declaration, found ${encryptionKeyCount} keys and ${exemptDeclarationCount} false declarations`,
    );
  }
  const knownUrlTypes = [canonicalUrlType, reversedUrlType];
  if (configuredRoutesGenerateKnownDuplicate()) {
    knownUrlTypes.push(
      generatedDuplicateCanonicalUrlType,
      generatedDuplicateReversedUrlType,
    );
  }
  const matchedUrlTypes = knownUrlTypes.filter(
    (urlTypeShape) => occurrenceCount(normalized, urlTypeShape) === 1,
  );
  if (matchedUrlTypes.length === 1) {
    return normalized.replace(matchedUrlTypes[0], canonicalUrlType);
  }
  const collapsed = collapseGeneratedZuuliUrlTypes(normalized);
  if (collapsed !== null) return collapsed;
  const start = normalized.indexOf("<key>CFBundleURLTypes</key>");
  const snippet =
    start >= 0 ? normalized.slice(start, start + 700) : "(no CFBundleURLTypes)";
  throw new Error(
    `refusing to normalize ${label}: expected exactly one known ZUULI URL type, found ${matchedUrlTypes.length}\n${snippet}`,
  );
}

function urlTypesBlock(normalized) {
  const key = "<key>CFBundleURLTypes</key>";
  const start = normalized.indexOf(key);
  if (start < 0) return null;
  const arrayStart = normalized.indexOf("<array>", start);
  if (arrayStart < 0) return null;
  let depth = 0;
  let cursor = arrayStart;
  let end = -1;
  while (cursor < normalized.length) {
    const nextOpen = normalized.indexOf("<array>", cursor);
    const nextClose = normalized.indexOf("</array>", cursor);
    if (nextClose < 0) break;
    if (nextOpen >= 0 && nextOpen < nextClose) {
      depth += 1;
      cursor = nextOpen + "<array>".length;
      continue;
    }
    depth -= 1;
    cursor = nextClose + "</array>".length;
    if (depth === 0) {
      end = cursor;
      break;
    }
  }
  if (end < 0) return null;
  const lineStart = normalized.lastIndexOf("\n", start) + 1;
  return normalized.slice(lineStart, end);
}

function collapseGeneratedZuuliUrlTypes(normalized) {
  const block = urlTypesBlock(normalized);
  if (!block) return null;
  const dicts = block.match(/<dict>[\s\S]*?<\/dict>/g) ?? [];
  if (dicts.length < 1 || dicts.length > 2) return null;
  if (dicts.length === 2 && !configuredRoutesGenerateKnownDuplicate()) return null;
  for (const dict of dicts) {
    const keys = [...dict.matchAll(/<key>([^<]+)<\/key>/g)].map((item) => item[1]);
    if (
      keys.length !== 2 ||
      keys.some((key) => key !== "CFBundleURLName" && key !== "CFBundleURLSchemes")
    ) {
      return null;
    }
    const name = dict.match(
      /<key>CFBundleURLName<\/key>\s*<string>([^<]*)<\/string>/,
    )?.[1];
    const scheme = dict.match(
      /<key>CFBundleURLSchemes<\/key>\s*<array>\s*<string>([^<]*)<\/string>\s*<\/array>/,
    )?.[1];
    // Xcode rewrites the source plist during `tauri ios build`. A correct
    // substitution leaves the scheme suffix; some runs replace the whole
    // `$(PRODUCT_BUNDLE_IDENTIFIER).…` value with the bundle id. Both are the
    // known ZUULI type and are restored to the unexpanded canonical name.
    const knownName =
      name === "$(PRODUCT_BUNDLE_IDENTIFIER).cash.free2z.zuuli" ||
      name === "cash.free2z.zuuli" ||
      name === "cash.free2z.zuuli.cash.free2z.zuuli";
    if (
      !knownName ||
      scheme !== "cash.free2z.zuuli" ||
      (dict.match(/<string>/g) ?? []).length !== 2
    ) {
      return null;
    }
  }
  return normalized.replace(block, canonicalUrlType);
}

function selfTest() {
  const generatedProject = [
    'DEVELOPMENT_TEAM = "F9AV5HKF6N";',
    'PRODUCT_NAME = "ZUULI";',
    'DEVELOPMENT_TEAM = "F9AV5HKF6N";',
    'PRODUCT_NAME = "ZUULI";',
  ].join("\n");
  const expectedProject = generatedProject
    .replaceAll(' = "', " = ")
    .replaceAll('";', ";");
  let normalizedFixture = normalizeBuildSetting(
    generatedProject,
    "DEVELOPMENT_TEAM",
    teamId,
    2,
  );
  normalizedFixture = normalizeBuildSetting(
    normalizedFixture,
    "PRODUCT_NAME",
    "ZUULI",
    2,
  );
  if (normalizedFixture !== expectedProject) {
    throw new Error("iOS basic project normalization self-test failed");
  }
  if (
    normalizePlist("<plist><dict/></plist>", "fixture") !==
    "<plist><dict/></plist>\n"
  ) {
    throw new Error("iOS plist normalization self-test failed");
  }
  const canonicalFixture = `<plist><dict>\n${canonicalUrlType}\n${exemptEncryptionDeclaration}\n</dict></plist>`;
  const reversedFixture = `<plist><dict>\n${reversedUrlType}\n${exemptEncryptionDeclaration}\n</dict></plist>`;
  const generatedDuplicateCanonicalFixture = `<plist><dict>\n${generatedDuplicateCanonicalUrlType}\n${exemptEncryptionDeclaration}\n</dict></plist>`;
  const generatedDuplicateReversedFixture = `<plist><dict>\n${generatedDuplicateReversedUrlType}\n${exemptEncryptionDeclaration}\n</dict></plist>`;
  if (
    normalizeInfoPlist(canonicalFixture, "canonical fixture") !==
      `${canonicalFixture}\n` ||
    normalizeInfoPlist(reversedFixture, "reversed fixture") !==
      `${canonicalFixture}\n` ||
    normalizeInfoPlist(
      generatedDuplicateCanonicalFixture,
      "generated duplicate canonical fixture",
    ) !== `${canonicalFixture}\n` ||
    normalizeInfoPlist(
      generatedDuplicateReversedFixture,
      "generated duplicate reversed fixture",
    ) !== `${canonicalFixture}\n`
  ) {
    throw new Error("iOS URL type ordering self-test failed");
  }
  const spacedReversed = reversedUrlType.replaceAll("\t", "  ");
  const mixedOrder = urlType([
    canonicalUrlTypeDictionary,
    reversedUrlTypeDictionary,
  ]);
  const expandedBundleId = canonicalUrlType.replace(
    "$(PRODUCT_BUNDLE_IDENTIFIER).cash.free2z.zuuli",
    "cash.free2z.zuuli",
  );
  const substitutedBundleId = canonicalUrlType.replace(
    "$(PRODUCT_BUNDLE_IDENTIFIER).cash.free2z.zuuli",
    "cash.free2z.zuuli.cash.free2z.zuuli",
  );
  if (
    normalizeInfoPlist(
      `<plist><dict>\n${spacedReversed}\n${exemptEncryptionDeclaration}\n</dict></plist>`,
      "spaced reversed fixture",
    ) !== `${canonicalFixture}\n` ||
    normalizeInfoPlist(
      `<plist><dict>\n${mixedOrder}\n${exemptEncryptionDeclaration}\n</dict></plist>`,
      "mixed key ordering fixture",
    ) !== `${canonicalFixture}\n` ||
    normalizeInfoPlist(
      `<plist><dict>\n${expandedBundleId}\n${exemptEncryptionDeclaration}\n</dict></plist>`,
      "expanded bundle identifier fixture",
    ) !== `${canonicalFixture}\n` ||
    normalizeInfoPlist(
      `<plist><dict>\n${substitutedBundleId}\n${exemptEncryptionDeclaration}\n</dict></plist>`,
      "substituted bundle identifier fixture",
    ) !== `${canonicalFixture}\n`
  ) {
    throw new Error("iOS generated URL type collapse self-test failed");
  }
  for (const [fixtureLabel, unexpectedUrlType] of [
    [
      "unknown URL name",
      canonicalUrlType.replace(
        "$(PRODUCT_BUNDLE_IDENTIFIER).cash.free2z.zuuli",
        "not.zuuli",
      ),
    ],
    [
      "three duplicate entries",
      urlType([
        canonicalUrlTypeDictionary,
        canonicalUrlTypeDictionary,
        canonicalUrlTypeDictionary,
      ]),
    ],
    [
      "mixed scheme names",
      generatedDuplicateCanonicalUrlType.replace(
        "<string>cash.free2z.zuuli</string>",
        "<string>attacker.example</string>",
      ),
    ],
    ["duplicate URL type keys", `${canonicalUrlType}\n${canonicalUrlType}`],
  ]) {
    let rejectedUnexpectedUrlType = false;
    try {
      normalizeInfoPlist(
        `<plist><dict>\n${unexpectedUrlType}\n${exemptEncryptionDeclaration}\n</dict></plist>`,
        fixtureLabel,
      );
    } catch (error) {
      rejectedUnexpectedUrlType = error instanceof Error;
    }
    if (!rejectedUnexpectedUrlType) {
      throw new Error(
        `iOS URL type normalization accepted unknown shape: ${fixtureLabel}`,
      );
    }
  }
  let rejectedUnknownUrlShape = false;
  try {
    normalizeInfoPlist(
      `<plist><dict>\n${exemptEncryptionDeclaration}\n</dict></plist>`,
      "unknown fixture",
    );
  } catch (error) {
    rejectedUnknownUrlShape =
      error instanceof Error &&
      error.message.includes("expected exactly one CFBundleURLTypes key");
  }
  if (!rejectedUnknownUrlShape) {
    throw new Error("iOS URL type normalization accepted an unknown shape");
  }
  let rejectedNonExemptEncryption = false;
  try {
    normalizeInfoPlist(
      canonicalFixture.replace("\t<false/>", "\t<true/>"),
      "non-exempt encryption fixture",
    );
  } catch (error) {
    rejectedNonExemptEncryption =
      error instanceof Error &&
      error.message.includes(
        "expected exactly one canonical exempt-encryption declaration",
      );
  }
  if (!rejectedNonExemptEncryption) {
    throw new Error("iOS plist normalization accepted non-exempt encryption");
  }
  const infoPlistPath = resolve(
    appDir,
    "src-tauri/gen/apple/zuuli_iOS/Info.plist",
  );
  const committedInfoPlist = readFileSync(infoPlistPath, "utf8");
  if (
    normalizeInfoPlist(committedInfoPlist, infoPlistPath) !== committedInfoPlist
  ) {
    throw new Error("committed iOS Info.plist is not canonical");
  }
  const remoteNotificationMode = [
    "\t<key>UIBackgroundModes</key>",
    "\t<array>",
    "\t\t<string>remote-notification</string>",
    "\t</array>",
  ].join("\n");
  if (!committedInfoPlist.includes(remoteNotificationMode)) {
    throw new Error(
      "committed iOS Info.plist is missing the remote-notification background mode",
    );
  }
  let rejectedUnexpectedShape = false;
  try {
    normalizeProject('DEVELOPMENT_TEAM = "F9AV5HKF6N";');
  } catch {
    rejectedUnexpectedShape = true;
  }
  if (!rejectedUnexpectedShape) {
    throw new Error("iOS project normalization accepted an unexpected shape");
  }
  const projectPath = resolve(
    appDir,
    "src-tauri/gen/apple/zuuli.xcodeproj/project.pbxproj",
  );
  const canonical = readFileSync(projectPath, "utf8");
  if (normalizeProject(canonical) !== canonical) {
    throw new Error("committed iOS project is not canonical");
  }
  const prepared = prepareManualSigningProject(canonical);
  if (prepared === canonical) {
    throw new Error("manual-signing preparation did not add guarded settings");
  }
  if (normalizeProject(prepared) !== canonical) {
    throw new Error(
      "unsigned manual-signing project did not normalize to canonical bytes",
    );
  }
  let tauriGenerated = normalizeBuildSetting(
    prepared,
    "DEVELOPMENT_TEAM",
    teamId,
    2,
  );
  tauriGenerated = normalizeBuildSetting(
    tauriGenerated,
    "PRODUCT_NAME",
    "ZUULI",
    2,
  );
  tauriGenerated = transformAppConfigurations(
    tauriGenerated,
    (body, configuration) => {
      const lines = body.split("\n");
      const canonicalProfile =
        configuration === "debug" ? '""' : `"${profileName}"`;
      replaceSetting(
        lines,
        "CODE_SIGN_STYLE",
        configuration === "debug" ? "Automatic" : "Manual",
        "Manual",
      );
      replaceSetting(lines, "DEVELOPMENT_TEAM", teamId, `"${teamId}"`);
      replaceSetting(
        lines,
        "PROVISIONING_PROFILE_SPECIFIER",
        canonicalProfile,
        `"${profileUuid}"`,
      );
      replaceSetting(
        lines,
        '"PROVISIONING_PROFILE_SPECIFIER[sdk=iphoneos*]"',
        canonicalProfile,
        `"${profileUuid}"`,
      );
      return lines.join("\n");
    },
  );
  tauriGenerated = tauriGenerated
    .replaceAll(
      `DEVELOPMENT_TEAM = ${teamId};`,
      `DEVELOPMENT_TEAM = "${teamId}";`,
    )
    .replaceAll("PRODUCT_NAME = ZUULI;", 'PRODUCT_NAME = "ZUULI";');
  if (normalizeProject(tauriGenerated) !== canonical) {
    throw new Error(
      "manual-signing project did not normalize to canonical bytes",
    );
  }
}

if (process.argv.includes("--self-test")) {
  selfTest();
  process.exit(0);
}

const projectPath = resolve(
  appDir,
  "src-tauri/gen/apple/zuuli.xcodeproj/project.pbxproj",
);
const infoPlistPath = resolve(
  appDir,
  "src-tauri/gen/apple/zuuli_iOS/Info.plist",
);
const entitlementsPath = resolve(
  appDir,
  "src-tauri/gen/apple/zuuli_iOS/zuuli_iOS.entitlements",
);

const project = readFileSync(projectPath, "utf8");
const normalizedProject = process.argv.includes("--prepare-manual-signing")
  ? prepareManualSigningProject(project)
  : normalizeProject(project);
if (normalizedProject !== project) {
  writeFileSync(projectPath, normalizedProject);
}

const infoPlist = readFileSync(infoPlistPath, "utf8");
const normalizedInfoPlist = normalizeInfoPlist(infoPlist, infoPlistPath);
if (normalizedInfoPlist !== infoPlist) {
  writeFileSync(infoPlistPath, normalizedInfoPlist);
}

const entitlements = readFileSync(entitlementsPath, "utf8");
const normalizedEntitlements = normalizePlist(entitlements, entitlementsPath);
if (normalizedEntitlements !== entitlements) {
  writeFileSync(entitlementsPath, normalizedEntitlements);
}
