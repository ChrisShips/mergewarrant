import { ArrowRight, MagnifyingGlass, X } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { Modal } from "./Modal";

export interface Command {
  id: string;
  label: string;
  hint: string;
  action: () => void;
}
export function CommandPalette({
  commands,
  onClose,
}: {
  commands: Command[];
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState(0);
  const matches = commands.filter((command) =>
    `${command.label} ${command.hint}`
      .toLowerCase()
      .includes(query.toLowerCase()),
  );
  const index = Math.min(selected, matches.length - 1);
  const activeId = matches[index]?.id;
  useEffect(() => {
    if (activeId)
      document
        .getElementById(`command-${activeId}`)
        ?.scrollIntoView({ block: "nearest" });
  }, [activeId]);
  function choose(command: Command) {
    onClose();
    command.action();
  }
  return (
    <Modal className="command-modal" titleId="command-title" onClose={onClose}>
      <div className="command-panel">
        <h2 id="command-title" className="sr-only">
          快捷命令
        </h2>
        <div className="command-search">
          <MagnifyingGlass size={22} />
          <input
            autoFocus
            aria-label="搜索命令或运行"
            placeholder="搜索命令、阶段或运行…"
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setSelected(0);
            }}
            onKeyDown={(event) => {
              if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                event.preventDefault();
                setSelected(
                  Math.max(
                    0,
                    Math.min(
                      matches.length - 1,
                      index + (event.key === "ArrowDown" ? 1 : -1),
                    ),
                  ),
                );
              } else if (event.key === "Enter" && matches[index]) {
                event.preventDefault();
                choose(matches[index]);
              }
            }}
            aria-controls="command-results"
            aria-activedescendant={
              matches[index] ? `command-${matches[index].id}` : undefined
            }
            role="combobox"
            aria-expanded="true"
            aria-autocomplete="list"
          />
          <button
            className="icon-button"
            onClick={onClose}
            aria-label="关闭快捷命令"
          >
            <X size={18} />
          </button>
        </div>
        <div
          className="command-results"
          role="listbox"
          id="command-results"
          aria-label="匹配命令"
        >
          {matches.map((command, position) => (
            <button
              type="button"
              role="option"
              aria-selected={position === index}
              id={`command-${command.id}`}
              className={position === index ? "active" : ""}
              key={command.id}
              onClick={() => choose(command)}
              onPointerMove={() => setSelected(position)}
            >
              <span>
                <strong>{command.label}</strong>
                <small>{command.hint}</small>
              </span>
              <ArrowRight size={16} />
            </button>
          ))}
          {matches.length === 0 && (
            <p className="table-empty">没有匹配的命令。</p>
          )}
        </div>
        <footer className="command-footer">
          <span>
            <kbd>↑ ↓</kbd> 选择
          </span>
          <span>
            <kbd>↵</kbd> 执行
          </span>
          <span>
            <kbd>esc</kbd> 关闭
          </span>
        </footer>
      </div>
    </Modal>
  );
}
