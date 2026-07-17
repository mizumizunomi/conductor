const FALLBACK_PROFILES = {
  claude: {
    levels: ["low", "medium", "high", "extra_high", "max", "ultracode"],
    default: "high",
    labels: {
      low: "Low",
      medium: "Medium",
      high: "High",
      extra_high: "Extra High",
      max: "Max",
      ultracode: "Ultracode",
    },
    native_map: {
      low: "low",
      medium: "medium",
      high: "high",
      extra_high: "max",
      max: "max",
      ultracode: "max",
    },
  },
  codex: {
    levels: ["low", "medium", "high", "xhigh", "ultra"],
    default: "high",
    labels: {
      low: "Light",
      medium: "Medium",
      high: "High",
      xhigh: "Extra High",
      ultra: "Ultra",
    },
    native_map: {
      low: "low",
      medium: "medium",
      high: "high",
      xhigh: "xhigh",
      ultra: "ultra",
    },
  },
};

export function effortProfile(caps, engine) {
  return caps?.effort_profiles?.[engine] ?? FALLBACK_PROFILES[engine] ?? FALLBACK_PROFILES.claude;
}

export function normalizeEffort(caps, engine, value) {
  const profile = effortProfile(caps, engine);
  return profile.levels.includes(value) ? value : profile.default;
}

export function effortOptions(caps, engine) {
  const profile = effortProfile(caps, engine);
  return profile.levels.map((value) => ({
    value,
    label: profile.labels?.[value] ?? value,
    native: profile.native_map?.[value] ?? value,
  }));
}

export function effortTitle(caps, engine, value) {
  const option = effortOptions(caps, engine).find((item) => item.value === value);
  if (!option) return value;
  if (engine === "claude" && value === "max") {
    return `${option.label} - native max + deep-turn guidance`;
  }
  if (engine === "claude" && value === "ultracode") {
    return `${option.label} - native max + parallel orchestration + verification`;
  }
  if (engine === "claude" && value === "extra_high") {
    return `${option.label} - native ${option.native} on the installed Claude CLI`;
  }
  return `${option.label} - native ${option.native}`;
}
