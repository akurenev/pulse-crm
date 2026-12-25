import { useId } from "react";

import "./McpRecordPermission.css";

interface McpRecordPermissionProps {
  checked: boolean;
  disabled: boolean;
  onChange: (checked: boolean) => void;
}

export function McpRecordPermission({ checked, disabled, onChange }: McpRecordPermissionProps) {
  const warning = useId();
  return (
    <div className="mcp-permission">
      <label>
        <input type="checkbox" autoComplete="off" checked={checked} disabled={disabled}
          aria-describedby={warning} onChange={(event) => onChange(event.target.checked)} />
        Разрешить чтение сделок, контактов и компаний
      </label>
      <div id={warning}>
        Внешний ИИ сможет получать имена, названия сделок и компаний, суммы сделок.
        {" "}Эти сведения могут содержать персональные данные. Проверьте, что у вас есть основание для их передачи.
      </div>
    </div>
  );
}
