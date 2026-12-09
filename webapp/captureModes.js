export const captureSections = {
  hearings: "Hearings and proceedings",
  other_orders: "Interim and other orders",
  final_orders_and_judgments: "Final orders and judgments",
  parties: "Parties and advocates",
  acts: "Acts and sections",
  interim_applications: "Interim applications",
  ack: "Acknowledgements",
  processes: "Court processes",
  main_matters: "Linked main matter references",
  extra_sections: "Other case details",
};

const legacyLabels = {
  complete: "Complete Case Data",
  case_hearings: "Case Information & Hearing Details Only",
  final_judgments: "Final Orders & Judgments Only",
};

export function captureLabel(mode) {
  if (!mode.startsWith("custom:")) return legacyLabels[mode];
  return mode.slice("custom:".length).split(",").map(section => captureSections[section]).filter(Boolean).join(", ") || "No data selected";
}

export function captureDownloads(mode) {
  const selected = mode.startsWith("custom:") ? mode.slice("custom:".length).split(",") : null;
  const hearings = selected ? selected.includes("hearings") : mode !== "final_judgments";
  const orders = selected ? selected.some(section => section === "other_orders" || section === "final_orders_and_judgments")
    : mode !== "case_hearings";
  return ["cases.csv", "cases.xlsx", ...(hearings ? ["hearings.csv"] : []),
    ...(orders ? ["orders.csv"] : []), ...(mode !== "complete" ? ["capture.json"] : [])];
}

export function captureStatus(row) {
  return row.mode_complete ? "Complete for selected mode" : row.complete ? "Complete" : "Partial";
}
