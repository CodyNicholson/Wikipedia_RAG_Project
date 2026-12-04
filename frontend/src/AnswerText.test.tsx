import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AnswerText } from "./AnswerText";

const noop = () => {};

describe("AnswerText", () => {
  it("turns [n] and [n, m] into source links, only for sources that exist", () => {
    const { container } = render(
      <AnswerText text={"Paris is the capital [1, 2]. Founded early [9]."} sourceCount={2} activeSource={null} onCite={noop} />,
    );
    const links = [...container.querySelectorAll("a.cite")].map((a) => a.getAttribute("href"));
    expect(links).toEqual(["#source-1", "#source-2"]);
    expect(container.textContent).toContain("[9]");
  });

  it("renders lists and bold text without raw HTML", () => {
    const { container } = render(
      <AnswerText text={"Facts:\n\n- **Big** city [1]\n- <b>old</b>"} sourceCount={1} activeSource={null} onCite={noop} />,
    );
    expect(container.querySelectorAll("li")).toHaveLength(2);
    expect(container.querySelector("strong")?.textContent).toBe("Big");
    expect(container.querySelector("b")).toBeNull();
    expect(container.textContent).toContain("<b>old</b>");
  });
});
