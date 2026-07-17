export function providerForEngine(snapshot, engine) {
  return (snapshot?.providers || []).find((provider) => provider.id === engine) || null;
}

export function capacityTone(provider) {
  if (!provider || provider.status !== "available" || provider.remaining_percent == null) return "unknown";
  const remaining = Number(provider.remaining_percent);
  if (!Number.isFinite(remaining)) return "unknown";
  if (remaining <= 10) return "critical";
  if (remaining <= 25) return "warning";
  return "healthy";
}

export function capacityState(snapshot, engine) {
  const provider = providerForEngine(snapshot, engine);
  const tone = capacityTone(provider);
  return {
    provider,
    tone,
    remaining: provider?.remaining_percent ?? null,
    shouldWarn: tone === "warning" || tone === "critical",
  };
}
