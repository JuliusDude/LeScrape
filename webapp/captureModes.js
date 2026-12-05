export const captureModes = {
  complete: {
    label: "Complete Case Data",
    description: "Case details, hearing proceedings, orders, PDFs, applications, and acknowledgements.",
  },
  case_hearings: {
    label: "Case Information & Hearing Details Only",
    description: "Case details, parties, acts, and hearing proceedings.",
  },
  final_judgments: {
    label: "Final Orders & Judgments Only",
    description: "Case identifiers, final orders and judgments, available PDFs, and extracted text.",
  },
};

export function captureStatus(row) {
  return row.mode_complete ? "Complete for selected mode" : row.complete ? "Complete" : "Partial";
}
