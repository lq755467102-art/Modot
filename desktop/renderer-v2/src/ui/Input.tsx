import type { InputHTMLAttributes, ReactNode, TextareaHTMLAttributes } from "react";
import { UiIcon, type UiIconName } from "../UiIcon";

export type InputSize = "sm" | "md" | "lg";

export interface InputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "size"> {
  size?: InputSize;
  leadingIcon?: UiIconName;
  trailing?: ReactNode;
  invalid?: boolean;
}

export function Input({
  size = "md",
  leadingIcon,
  trailing,
  invalid = false,
  disabled,
  className,
  ...rest
}: InputProps) {
  return (
    <span
      className={className ? `ui-input-wrap ${className}` : "ui-input-wrap"}
      data-size={size}
      data-invalid={invalid || undefined}
      data-disabled={disabled || undefined}
    >
      {leadingIcon && (
        <span className="ui-input-icon" aria-hidden="true">
          <UiIcon name={leadingIcon} size={size === "sm" ? "sm" : "md"} />
        </span>
      )}
      <input
        disabled={disabled}
        aria-invalid={invalid || undefined}
        className="ui-input-field"
        {...rest}
      />
      {trailing}
    </span>
  );
}

export interface TextareaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  invalid?: boolean;
}

export function Textarea({ invalid = false, className, ...rest }: TextareaProps) {
  return (
    <textarea
      aria-invalid={invalid || undefined}
      data-invalid={invalid || undefined}
      className={className ? `ui-textarea ${className}` : "ui-textarea"}
      {...rest}
    />
  );
}
