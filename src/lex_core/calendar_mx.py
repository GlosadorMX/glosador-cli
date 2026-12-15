"""Computo determinista de dias habiles en Mexico (CFF Art. 12 / LFPIORPI)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

DAY = timedelta(days=1)


def _valid_iso_day(value: str) -> str:
    parsed = date.fromisoformat(value)
    if value != parsed.isoformat() or parsed.year > 9998:
        raise ValueError("Fecha fuera del formato YYYY-MM-DD admitido")
    return value


DayStr = Annotated[
    str,
    Field(pattern=r"^\d{4}-\d{2}-\d{2}$"),
    AfterValidator(_valid_iso_day),
]


class BusinessCalendar(BaseModel):
    """Calendario de dias habiles e inhabiles para computo legal de plazos."""

    model_config = ConfigDict(extra="forbid")

    fuente: str = Field(min_length=1, max_length=128)
    desde: DayStr
    hasta: DayStr
    inhabiles: list[DayStr] = Field(
        default_factory=list,
        description="Fechas inhabiles declaradas (ademas de sabados y domingos salvo habilitacion).",
    )
    validado: bool = True
    fines_de_semana_habilitados: list[DayStr] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_range(self) -> BusinessCalendar:
        if not self.validado:
            raise ValueError("Se requiere calendario validado")
        for day in self.fines_de_semana_habilitados:
            if (
                day in self.inhabiles
                or date.fromisoformat(day).weekday() < 5
                or not self.desde <= day <= self.hasta
            ):
                raise ValueError("Habilitacion de fin de semana contradictoria")
        if self.desde > self.hasta or any(
            not self.desde <= d <= self.hasta for d in self.inhabiles
        ):
            raise ValueError("Cobertura de calendario invalida")
        return self

    def is_business_day(self, day: date) -> bool:
        iso = day.isoformat()
        if iso in self.inhabiles:
            return False
        if day.weekday() >= 5 and iso not in self.fines_de_semana_habilitados:
            return False
        return True

    def add_business_days(self, start: date, n: int) -> date:
        """Suma n dias habiles estrictamente posteriores a start."""
        if n <= 0:
            raise ValueError("n debe ser >= 1")
        current = start
        remaining = n
        while remaining > 0:
            current += DAY
            if current.isoformat() > self.hasta:
                raise ValueError(f"Calendario {self.fuente} sin cobertura mas alla de {self.hasta}")
            if self.is_business_day(current):
                remaining -= 1
        return current

    def uif_monthly_due_date(self, act_date: date) -> date:
        """Art. 23 LFPIORPI: a mas tardar el dia 17 del mes inmediato siguiente (recorre al habil siguiente)."""
        if act_date.month == 12:
            target = date(act_date.year + 1, 1, 17)
        else:
            target = date(act_date.year, act_date.month + 1, 17)
        while not self.is_business_day(target):
            target += DAY
        return target


# Feriados legales federales base (LFT Art. 74 / CFF Art. 12) + dias generales SAT 2024-2027.
DEFAULT_MX_LEGAL_HOLIDAYS: tuple[str, ...] = (
    # 2024
    "2024-01-01", "2024-02-05", "2024-03-18", "2024-05-01",
    "2024-09-16", "2024-10-01", "2024-11-18", "2024-12-25",
    # 2025
    "2025-01-01", "2025-02-03", "2025-03-17", "2025-05-01",
    "2025-09-16", "2025-11-17", "2025-12-25",
    # 2026
    "2026-01-01", "2026-02-02", "2026-03-16", "2026-05-01",
    "2026-09-16", "2026-11-16", "2026-12-25",
    # 2027
    "2027-01-01", "2027-02-01", "2027-03-15", "2027-05-01",
    "2027-09-16", "2027-11-15", "2027-12-25",
)


def default_sat_uif_calendar() -> BusinessCalendar:
    return BusinessCalendar(
        fuente="cff:12+lft:74+uif",
        desde="2024-01-01",
        hasta="2028-12-31",
        inhabiles=list(DEFAULT_MX_LEGAL_HOLIDAYS),
        validado=True,
    )
