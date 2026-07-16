export function filterPaletteItems(items, query, limit = 12) {
  const needle = query.trim().toLocaleLowerCase("ru");
  const filtered = needle
    ? items.filter((item) => `${item.label} ${item.hint || ""} ${item.keywords || ""}`.toLocaleLowerCase("ru").includes(needle))
    : items;
  return filtered.slice(0, limit);
}

export function movePaletteIndex(index, direction, length) {
  if (length <= 0) return 0;
  return Math.max(0, Math.min(index + direction, length - 1));
}
