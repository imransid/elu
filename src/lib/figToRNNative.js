/**
 * figToRNNative.js — assemble a bare React Native CLI project that renders each
 * decoded screen PIXEL-PERFECT.
 *
 * Engine: each screen is the exact decoder SVG (figDecode buildDoc().renderNodeSVG —
 * the same vector description that's pixel-perfect in the web preview), drawn NATIVELY
 * with react-native-svg's <SvgXml> and scaled to the device width. This is real
 * vector rendering (paths, gradients, images, text, clip paths) — not a flat image,
 * and not a lossy <View>/<Text> reconstruction (which drops gradients/glyphs/nav).
 *
 * Stack: bare @react-native-community/cli · React Navigation native-stack ·
 * react-native-svg. Faithful = static + navigable.
 *
 *   genRNNativeProject(doc, screens, { designWidth, appName })
 *   // doc = buildDoc(); screens = [{ id, name, width, height }]
 *   // -> { appName, files: { path: content }, screens: [...] }
 */

function compName(name, i) {
  let s = String(name || `Screen${i}`).replace(/[^A-Za-z0-9]+/g, " ").trim().split(" ").filter(Boolean)
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1)).join("");
  if (!s) s = `Screen${i}`;
  if (/^[0-9]/.test(s)) s = "S" + s;
  return s;
}

// Safe to embed an SVG string inside a JS template literal.
const escTemplate = (svg) => String(svg || "").replace(/\\/g, "\\\\").replace(/`/g, "\\`").replace(/\$\{/g, "\\${");

export function genRNNativeProject(doc, screens, opts = {}) {
  const appName = (opts.appName || "FaithfulApp").replace(/[^A-Za-z0-9]/g, "") || "FaithfulApp";

  const used = new Set();
  const comps = [];
  for (let i = 0; i < screens.length; i++) {
    const s = screens[i];
    const w = s.width || opts.designWidth || 390;
    const frameH = s.height || 844;
    // Render the FULL content height so a scroll area below the frame isn't clipped.
    let fullH = frameH;
    try { fullH = Math.max(frameH, doc.contentHeight(s.id) || frameH); } catch (e) { /* keep frameH */ }
    let svg = "";
    try { svg = doc.renderNodeSVG(s.id, { height: fullH }); } catch (e) { svg = ""; }
    let c = compName(s.name, i + 1);
    while (used.has(c)) c += "_";
    used.add(c);
    comps.push({ comp: c, name: s.name, width: w, height: fullH, frameHeight: frameH, svg });
  }

  const files = {};

  for (const c of comps) {
    files[`src/screens/${c.comp}.jsx`] =
`import React from 'react';
import { ScrollView, View, useWindowDimensions } from 'react-native';
import { SvgXml } from 'react-native-svg';

// PIXEL-PERFECT: the exact SVG from the faithful decoder, rendered natively
// (vector paths, gradients, images, text) and scaled to the device width.
const xml = \`${escTemplate(c.svg)}\`;

export default function ${c.comp}() {
  const { width, height: winH } = useWindowDimensions();
  // scale the design to the device width; height follows the content (${c.height}px design).
  const contentH = (width * ${c.height}) / ${c.width};
  const svg = <SvgXml xml={xml} width={width} height={contentH} />;
  // SMART: only scroll when the content is taller than the screen; otherwise a
  // fixed View (no bounce) — like a senior dev would wire it.
  if (contentH > winH + 1) {
    return (
      <ScrollView style={{ flex: 1, backgroundColor: '#000' }} contentContainerStyle={{ alignItems: 'center' }} showsVerticalScrollIndicator={false}>
        {svg}
      </ScrollView>
    );
  }
  return <View style={{ flex: 1, backgroundColor: '#000', alignItems: 'center' }}>{svg}</View>;
}
`;
  }

  const navImports = comps.map((c) => `import ${c.comp} from '../screens/${c.comp}';`).join("\n");
  const navScreens = comps.map((c) => `        <Stack.Screen name=${JSON.stringify(c.comp)} component={${c.comp}} />`).join("\n");
  files["src/navigation/AppNavigator.jsx"] =
`import React from 'react';
import { createNativeStackNavigator } from '@react-navigation/native-stack';
${navImports}

const Stack = createNativeStackNavigator();

export default function AppNavigator() {
  return (
    <Stack.Navigator screenOptions={{ headerShown: false, contentStyle: { backgroundColor: '#000' } }}>
${navScreens}
    </Stack.Navigator>
  );
}
`;

  files["App.jsx"] =
`import React from 'react';
import { NavigationContainer } from '@react-navigation/native';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import AppNavigator from './src/navigation/AppNavigator';

// Faithful, pixel-perfect React Native transcription (static + navigable).
export default function App() {
  return (
    <SafeAreaProvider>
      <NavigationContainer>
        <AppNavigator />
      </NavigationContainer>
    </SafeAreaProvider>
  );
}
`;

  files["index.js"] =
`import { AppRegistry } from 'react-native';
import App from './App';
import { name as appName } from './app.json';
AppRegistry.registerComponent(appName, () => App);
`;

  files["app.json"] = JSON.stringify({ name: appName, displayName: appName }, null, 2) + "\n";

  files["package.json"] = JSON.stringify({
    name: appName.toLowerCase(),
    version: "0.0.1",
    private: true,
    scripts: { android: "react-native run-android", ios: "react-native run-ios", start: "react-native start" },
    dependencies: {
      "react": "18.3.1",
      "react-native": "0.76.5",
      "react-native-svg": "^15.8.0",
      "@react-navigation/native": "^7.0.14",
      "@react-navigation/native-stack": "^7.1.14",
      "react-native-safe-area-context": "^5.1.0",
      "react-native-screens": "^4.4.0",
    },
    devDependencies: {
      "@babel/core": "^7.25.2", "@babel/runtime": "^7.25.0",
      "@react-native/babel-preset": "0.76.5", "@react-native/metro-config": "0.76.5",
    },
    engines: { node: ">=18" },
  }, null, 2) + "\n";

  files["babel.config.js"] = `module.exports = { presets: ['module:@react-native/babel-preset'] };\n`;
  files["metro.config.js"] = `const { getDefaultConfig, mergeConfig } = require('@react-native/metro-config');\nmodule.exports = mergeConfig(getDefaultConfig(__dirname), {});\n`;
  files[".gitignore"] = "node_modules/\nios/Pods/\n*.log\n.DS_Store\n";
  files["README.md"] =
`# ${appName}

Faithful, **pixel-perfect** React Native (bare CLI). Each screen renders the exact
decoder SVG via \`react-native-svg\` <SvgXml> — real native vectors (paths, gradients,
images, text), scaled to device width. React Navigation native-stack. Static + navigable.

## Run
\`\`\`bash
yarn   # or npm install
cd ios && pod install && cd ..   # iOS only
yarn ios   # or: yarn android
\`\`\`

Screens: ${comps.map((c) => c.comp).join(", ")}.
`;

  return { appName, files, screens: comps.map((c) => ({ name: c.name, comp: c.comp, width: c.width, height: c.height })) };
}
