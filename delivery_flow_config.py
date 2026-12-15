from pathlib import Path


DEFAULT_DELIVERY_FLOW_CONFIG_PATH = "prompts/delivery_flow.txt"


class DeliveryFlowConfig:
    def __init__(self, path=DEFAULT_DELIVERY_FLOW_CONFIG_PATH):
        self.path = Path(path)
        self.statement = ""
        self.consent_notice = ""
        self.delay_seconds = 30
        self.tutorial = ""
        self.reload()

    def reload(self):
        if not self.path.exists():
            self.statement = ""
            self.consent_notice = ""
            self.delay_seconds = 30
            self.tutorial = ""
            return

        sections = self._parse_sections(self.path.read_text(encoding="utf-8"))
        self.statement = sections.get("发货声明", "").strip()
        self.consent_notice = sections.get("默认同意提示", "").strip()
        self.delay_seconds = self._parse_delay(sections.get("卡密发送延迟秒数", "30"))
        self.tutorial = sections.get("登录教程", "").strip()

    def _parse_delay(self, value):
        try:
            return max(0, int(str(value).strip()))
        except ValueError:
            return 30

    def _parse_sections(self, content):
        sections = {}
        current_name = None
        current_lines = []

        def flush():
            if current_name:
                sections[current_name] = "\n".join(current_lines).strip()

        for raw_line in str(content or "").splitlines():
            line = raw_line.strip()
            if line.startswith("[") and line.endswith("]"):
                flush()
                current_name = line[1:-1].strip()
                current_lines = []
                continue
            if current_name:
                current_lines.append(raw_line)

        flush()
        return sections
