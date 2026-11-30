import { render, screen, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import DatasetActivityLog, { formatActivityTime, shortTime } from "../DatasetActivityLog";
import { jsonResponse } from "../../testUtils";

const page = (items, total) => ({ items, total, limit: 8, offset: 0 });

const row = (n, overrides = {}) => ({
  id: `row-${n}:1`,
  user_id: "u-1",
  user_name: "Asha Rao",
  timestamp: "2026-11-26T09:15:00Z",
  action: "file.updated",
  action_label: "Edited file details",
  target_type: "file",
  target_name: `rainfall-${n}.csv`,
  changed: ["title", "licence"],
  ...overrides,
});

function renderLog(props = {}) {
  return render(
    <MemoryRouter>
      <DatasetActivityLog datasetId="ds-1" refreshKey={0} {...props} />
    </MemoryRouter>
  );
}

afterEach(() => {
  jest.restoreAllMocks();
});

test("rows start collapsed and expand to show the details", async () => {
  jest.spyOn(global, "fetch").mockImplementation(() =>
    jsonResponse(page([row(1), row(2, { action: "file.deleted", action_label: "Deleted file", changed: [] })], 2))
  );
  renderLog({ currentUserId: "u-1" });

  const first = await screen.findByRole("button", { name: /Edited file details/ });
  expect(first).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByText("rainfall-2.csv")).toHaveClass("is-gone");

  fireEvent.click(first);
  expect(first).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("link", { name: "Asha Rao" })).toHaveAttribute("href", "/profile?id=u-1");
  expect(screen.getByText("You")).toBeInTheDocument();
  expect(screen.getByText("title, licence")).toBeInTheDocument();
  expect(screen.getByText(/^November 26, 2026/)).toBeInTheDocument();

  // Opening another row closes the first.
  const second = screen.getByRole("button", { name: /Deleted file/ });
  fireEvent.click(second);
  expect(second).toHaveAttribute("aria-expanded", "true");
  expect(first).toHaveAttribute("aria-expanded", "false");
  expect(global.fetch.mock.calls[0][0]).toContain("kind=all");
});

test("the filter asks the server for that kind", async () => {
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockImplementationOnce(() => jsonResponse(page([row(1)], 9)))
    .mockImplementationOnce(() =>
      jsonResponse(page([row(3, { action: "owner.added", action_label: "Added owner", target_type: "owner", target_name: "Ravi K" })], 1))
    );
  renderLog();
  await screen.findByText("rainfall-1.csv");
  expect(screen.getByText("9 entries")).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("Show"), { target: { value: "owners" } });
  expect(await screen.findByText("Ravi K")).toBeInTheDocument();
  expect(fetchMock.mock.calls[1][0]).toContain("kind=owners");
  expect(screen.getByText("1 entry")).toBeInTheDocument();
});

test("loads older activity", async () => {
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockImplementationOnce(() => jsonResponse(page([row(1)], 2)))
    .mockImplementationOnce(() => jsonResponse(page([row(2)], 2)));
  renderLog();

  fireEvent.click(await screen.findByRole("button", { name: "Show older (1 more)" }));
  expect(await screen.findByText("rainfall-2.csv")).toBeInTheDocument();
  expect(fetchMock.mock.calls[1][0]).toContain("offset=1");
});

test("shows the API error with a retry", async () => {
  jest
    .spyOn(global, "fetch")
    .mockImplementationOnce(() => jsonResponse({ detail: "No permission" }, { ok: false, status: 403 }))
    .mockImplementationOnce(() => jsonResponse(page([row(1)], 1)));
  renderLog();
  expect(await screen.findByRole("alert")).toHaveTextContent("No permission");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("rainfall-1.csv")).toBeInTheDocument();
});

test("shows an empty state", async () => {
  jest.spyOn(global, "fetch").mockImplementation(() => jsonResponse(page([], 0)));
  renderLog();
  expect(await screen.findByText(/No activity yet/)).toBeInTheDocument();
});

test("formats short and full times", () => {
  const now = new Date(2026, 10, 26, 15, 0);
  expect(shortTime(new Date(2026, 10, 26, 14, 59, 40).toISOString(), now)).toBe("Now");
  expect(shortTime(new Date(2026, 10, 26, 14, 45).toISOString(), now)).toBe("15m");
  expect(shortTime(new Date(2026, 10, 26, 12, 0).toISOString(), now)).toBe("3h");
  expect(shortTime(new Date(2026, 10, 25, 9, 0).toISOString(), now)).toBe("Yesterday");
  expect(shortTime(new Date(2026, 10, 19, 9, 0).toISOString(), now)).toBe("Nov 19");
  expect(shortTime(new Date(2025, 11, 3, 9, 0).toISOString(), now)).toBe("Dec 3, 2025");
  expect(formatActivityTime("2026-11-26T09:15:00Z")).toMatch(/^November 26, 2026/);
});
