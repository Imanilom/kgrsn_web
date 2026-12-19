import { useState } from "react";

export default function KitchenFilter({
  dapurs = [],
  selectedIds = [],
  onSelectedIdsChange,
  groupBy = "gabungan",
  onGroupByChange,
  customGroups = [],
  onCustomGroupsChange,
  restricted = false,
  label = "Dapur",
}) {
  const [open, setOpen] = useState(false);

  const toggleKitchen = (id) => {
    if (restricted) return;
    const value = String(id);
    const exists = selectedIds.includes(value);
    onSelectedIdsChange(
      exists
        ? selectedIds.filter(item => item !== value)
        : [...selectedIds, value],
    );
  };

  const toggleCustomKitchen = (groupIndex, kitchenId) => {
    const value = String(kitchenId);
    const next = customGroups.map((group, index) => ({
      ...group,
      dapur_ids: index === groupIndex
        ? (group.dapur_ids.includes(value)
          ? group.dapur_ids.filter(item => item !== value)
          : [...group.dapur_ids, value])
        : group.dapur_ids.filter(item => item !== value),
    }));
    onCustomGroupsChange(next);
  };

  const updateCustomLabel = (groupIndex, value) => {
    onCustomGroupsChange(customGroups.map((group, index) =>
      index === groupIndex ? { ...group, label: value } : group
    ));
  };

  const addCustomGroup = () => {
    onCustomGroupsChange([
      ...customGroups,
      { label: `Kelompok ${customGroups.length + 1}`, dapur_ids: [] },
    ]);
  };

  const removeCustomGroup = (groupIndex) => {
    if (customGroups.length <= 1) return;
    onCustomGroupsChange(customGroups.filter((_, index) => index !== groupIndex));
  };

  const displayLabel = selectedIds.length === 0
    ? `Semua ${label}`
    : selectedIds.length === 1
      ? dapurs.find(item => String(item.id) === selectedIds[0])?.nama || `1 ${label}`
      : `${selectedIds.length} ${label} dipilih`;

  return (
    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
      <div style={{ position: "relative", minWidth: 220 }}>
        <button
          type="button"
          className="form-control"
          style={{ width: "100%", textAlign: "left", cursor: restricted ? "default" : "pointer" }}
          onClick={() => !restricted && setOpen(value => !value)}
          aria-expanded={open}
        >
          {displayLabel}
          {!restricted && <span style={{ float: "right" }}>▾</span>}
        </button>
        {open && !restricted && (
          <div style={{
            position: "absolute",
            zIndex: 30,
            top: "calc(100% + 6px)",
            left: 0,
            width: 290,
            maxHeight: 280,
            overflowY: "auto",
            background: "white",
            border: "1px solid var(--color-border)",
            borderRadius: 10,
            boxShadow: "0 10px 30px rgba(15,23,42,0.12)",
            padding: 8,
          }}>
            <label style={{ display: "flex", alignItems: "center", gap: 8, padding: "7px 8px", cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={selectedIds.length === 0}
                onChange={() => onSelectedIdsChange([])}
              />
              <strong>Semua {label}</strong>
            </label>
            {dapurs.map(item => (
              <label key={item.id} style={{ display: "flex", alignItems: "center", gap: 8, padding: "7px 8px", cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={selectedIds.includes(String(item.id))}
                  onChange={() => toggleKitchen(item.id)}
                />
                {item.nama}
              </label>
            ))}
            <button
              type="button"
              className="btn btn-primary btn-sm"
              style={{ width: "100%", marginTop: 6 }}
              onClick={() => setOpen(false)}
            >
              Terapkan
            </button>
          </div>
        )}
      </div>

      <select
        aria-label="Mode pengelompokan dapur"
        className="form-control"
        style={{ width: 150 }}
        value={groupBy}
        onChange={event => onGroupByChange(event.target.value)}
      >
        <option value="dapur">Per dapur</option>
        <option value="gabungan">Gabungan</option>
        <option value="kustom">Kelompok kustom</option>
      </select>

      {groupBy === "kustom" && (
        <div style={{
          width: "100%",
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
          gap: 8,
        }}>
          {customGroups.map((group, groupIndex) => (
            <div key={groupIndex} style={{
              border: "1px solid var(--color-border)",
              borderRadius: 10,
              background: "white",
              padding: 10,
            }}>
              <input
                className="form-control"
                style={{ width: "100%", marginBottom: 8, fontWeight: 700 }}
                aria-label={`Nama kelompok ${groupIndex + 1}`}
                value={group.label}
                onChange={event => updateCustomLabel(groupIndex, event.target.value)}
              />
              {customGroups.length > 1 && (
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  style={{ marginBottom: 6, padding: "3px 6px" }}
                  onClick={() => removeCustomGroup(groupIndex)}
                >
                  Hapus kelompok
                </button>
              )}
              {dapurs
                .filter(item => selectedIds.length === 0 || selectedIds.includes(String(item.id)))
                .map(item => (
                  <label key={item.id} style={{ display: "flex", alignItems: "center", gap: 8, padding: "4px 2px", cursor: "pointer", fontSize: 12 }}>
                    <input
                      type="checkbox"
                      checked={group.dapur_ids.includes(String(item.id))}
                      onChange={() => toggleCustomKitchen(groupIndex, item.id)}
                    />
                    {item.nama}
                  </label>
                ))}
            </div>
          ))}
          <button
            type="button"
            className="btn btn-ghost"
            style={{ minHeight: 44 }}
            onClick={addCustomGroup}
          >
            + Tambah kelompok
          </button>
        </div>
      )}
    </div>
  );
}
