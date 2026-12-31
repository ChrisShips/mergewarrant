import { CheckCircle, WarningCircle, X } from "@phosphor-icons/react";
import { useEffect } from "react";

export interface ToastMessage {
  id: number;
  text: string;
  tone: "success" | "failed" | "retried";
}
function Toast({
  message,
  onClose,
}: {
  message: ToastMessage;
  onClose: (id: number) => void;
}) {
  useEffect(() => {
    if (message.tone !== "success") return;
    const timer = window.setTimeout(() => onClose(message.id), 8000);
    return () => window.clearTimeout(timer);
  }, [message.id, message.tone, onClose]);
  return (
    <div
      className={`toast ${message.tone}`}
      role={message.tone === "failed" ? "alert" : "status"}
    >
      {message.tone === "success" ? (
        <CheckCircle size={21} />
      ) : (
        <WarningCircle size={21} />
      )}
      <p>{message.text}</p>
      <button
        type="button"
        className="icon-button"
        onClick={() => onClose(message.id)}
        aria-label="关闭通知"
      >
        <X size={16} />
      </button>
      {message.tone === "success" && <span className="toast-countdown" />}
    </div>
  );
}
export function Toasts({
  messages,
  onClose,
}: {
  messages: ToastMessage[];
  onClose: (id: number) => void;
}) {
  return (
    <div className="toast-stack" aria-label="操作通知">
      {messages.map((message) => (
        <Toast key={message.id} message={message} onClose={onClose} />
      ))}
    </div>
  );
}
