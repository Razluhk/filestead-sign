"""Synthetic German PDF fixtures for integration and signing tests.

Every value that could identify a person or organisation is represented by an
explicit placeholder. The documents are realistic enough to exercise layout,
pagination and text encoding, but they are not legal templates.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from typing import Iterable, Sequence

from fpdf import FPDF
from pypdf import PdfReader


@dataclass(frozen=True, slots=True)
class GermanDocumentCase:
    """One generated document and the stable properties tests may assert."""

    slug: str
    title: str
    category: str
    pdf_bytes: bytes
    expected_pages: int
    technical_profile: tuple[str, ...]


class _CorpusPdf(FPDF):
    """Small layout helper with a deterministic footer and metadata."""

    document_title: str

    def __init__(self, document_title: str) -> None:
        super().__init__(unit="mm", format="A4")
        self.document_title = document_title
        self.set_margins(18, 18, 18)
        self.set_auto_page_break(auto=False)
        self.set_title(document_title)
        self.set_author("Filestead Sign synthetic test corpus")
        self.set_subject("Synthetic German PDF for automated tests")
        self.set_creator("Filestead Sign test suite")
        self.set_creation_date(datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc))
        self.alias_nb_pages()

    def footer(self) -> None:
        self.set_y(-12)
        self.set_draw_color(185, 185, 185)
        self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
        self.set_y(-10)
        self.set_font("helvetica", size=7)
        self.set_text_color(95, 95, 95)
        self.cell(
            0,
            5,
            f"Synthetisches Testdokument | Seite {self.page_no()}/{{nb}}",
            align="C",
        )


class _DocumentBuilder:
    """Convenience API for varied but predictable business-document layouts."""

    def __init__(self, title: str, subtitle: str) -> None:
        self.pdf = _CorpusPdf(title)
        self.title = title
        self.subtitle = subtitle

    def page(self, *, orientation: str = "P", style: str = "formal") -> None:
        self.pdf.add_page(orientation=orientation)
        if style == "banner":
            self.pdf.set_fill_color(32, 74, 103)
            self.pdf.rect(0, 0, self.pdf.w, 34, style="F")
            self.pdf.set_xy(18, 11)
            self.pdf.set_text_color(255, 255, 255)
        elif style == "form":
            self.pdf.set_fill_color(236, 242, 246)
            self.pdf.rect(0, 0, self.pdf.w, 28, style="F")
            self.pdf.set_xy(18, 8)
            self.pdf.set_text_color(25, 52, 72)
        else:
            self.pdf.set_xy(18, 12)
            self.pdf.set_text_color(25, 52, 72)

        self.pdf.set_font("helvetica", "B", 16)
        self.pdf.cell(0, 8, self.title)
        self.pdf.ln(9)
        self.pdf.set_font("helvetica", size=8)
        self.pdf.cell(0, 5, self.subtitle)
        self.pdf.ln(10 if style != "banner" else 13)
        self.pdf.set_text_color(30, 30, 30)

    def notice(self, text: str) -> None:
        self.pdf.set_fill_color(248, 244, 225)
        self.pdf.set_draw_color(184, 155, 67)
        self.pdf.set_font("helvetica", "B", 8)
        self.pdf.multi_cell(0, 6, text, border=1, fill=True)
        self.pdf.ln(4)

    def section(self, heading: str, body: str) -> None:
        self.pdf.set_fill_color(232, 238, 242)
        self.pdf.set_text_color(25, 52, 72)
        self.pdf.set_font("helvetica", "B", 10)
        self.pdf.multi_cell(0, 7, heading, fill=True)
        self.pdf.set_x(self.pdf.l_margin)
        self.pdf.set_text_color(30, 30, 30)
        self.pdf.set_font("helvetica", size=9)
        self.pdf.multi_cell(0, 5, body)
        self.pdf.ln(3)

    def paragraph(self, text: str, *, bold: bool = False) -> None:
        self.pdf.set_font("helvetica", "B" if bold else "", 9)
        self.pdf.multi_cell(0, 5, text)
        self.pdf.ln(2)

    def key_values(self, rows: Iterable[tuple[str, str]]) -> None:
        width = self.pdf.epw
        for label, value in rows:
            self.pdf.set_font("helvetica", "B", 9)
            self.pdf.set_fill_color(242, 245, 247)
            self.pdf.cell(width * 0.31, 8, label, border=1, fill=True)
            self.pdf.set_font("helvetica", size=9)
            self.pdf.cell(width * 0.69, 8, value, border=1)
            self.pdf.ln(8)
        self.pdf.ln(4)

    def table(
        self,
        headers: Sequence[str],
        rows: Sequence[Sequence[str]],
        widths: Sequence[float],
    ) -> None:
        self.pdf.set_font("helvetica", "B", 8)
        self.pdf.set_fill_color(32, 74, 103)
        self.pdf.set_text_color(255, 255, 255)
        for header, width in zip(headers, widths, strict=True):
            self.pdf.cell(width, 8, header, border=1, fill=True)
        self.pdf.ln(8)
        self.pdf.set_text_color(30, 30, 30)
        self.pdf.set_font("helvetica", size=8)
        for row_index, row in enumerate(rows):
            self.pdf.set_fill_color(246, 248, 249)
            for value, width in zip(row, widths, strict=True):
                self.pdf.cell(
                    width,
                    8,
                    value,
                    border=1,
                    fill=row_index % 2 == 1,
                )
            self.pdf.ln(8)
        self.pdf.ln(4)

    def checkbox(self, label: str, *, checked: bool = False) -> None:
        x = self.pdf.get_x()
        y = self.pdf.get_y()
        self.pdf.rect(x, y + 1, 4, 4)
        if checked:
            self.pdf.set_font("helvetica", "B", 8)
            self.pdf.text(x + 0.8, y + 4.2, "X")
        self.pdf.set_x(x + 7)
        self.pdf.set_font("helvetica", size=9)
        self.pdf.multi_cell(self.pdf.epw - 7, 6, label)
        self.pdf.set_x(self.pdf.l_margin)

    def signature_lines(self, labels: Sequence[str]) -> None:
        self.pdf.ln(5)
        column_width = self.pdf.epw / len(labels)
        y = self.pdf.get_y() + 12
        for index, label in enumerate(labels):
            x = self.pdf.l_margin + index * column_width
            self.pdf.line(x, y, x + column_width - 8, y)
            self.pdf.set_xy(x, y + 1)
            self.pdf.set_font("helvetica", size=7)
            self.pdf.cell(column_width - 8, 5, label)
        self.pdf.set_y(y + 10)

    def bytes(self) -> bytes:
        return bytes(self.pdf.output())


_SYNTHETIC_NOTICE = (
    "Nur für automatisierte Tests. Alle Parteien, Kennzeichen und Kontaktdaten "
    "sind Platzhalter. Dieses Dokument entfaltet keine rechtliche Wirkung."
)


def _case(
    slug: str,
    title: str,
    category: str,
    expected_pages: int,
    technical_profile: tuple[str, ...],
    build: bytes,
) -> GermanDocumentCase:
    reader = PdfReader(BytesIO(build))
    actual_pages = len(reader.pages)
    if actual_pages != expected_pages:
        raise AssertionError(f"{slug}: expected {expected_pages} pages, generated {actual_pages}")
    if not build.startswith(b"%PDF-"):
        raise AssertionError(f"{slug}: generated payload is not a PDF")
    return GermanDocumentCase(
        slug=slug,
        title=title,
        category=category,
        pdf_bytes=build,
        expected_pages=expected_pages,
        technical_profile=technical_profile,
    )


def _arbeitsvertrag() -> GermanDocumentCase:
    title = "Arbeitsvertrag"
    doc = _DocumentBuilder(title, "Unbefristetes Beschäftigungsverhältnis")
    doc.page(style="banner")
    doc.notice(_SYNTHETIC_NOTICE)
    doc.key_values(
        (
            ("Arbeitgeberseite", "[ORGANISATION]"),
            ("Beschäftigte Person", "[PERSON]"),
            ("Beginn", "[DATUM]"),
            ("Arbeitsort", "[ARBEITSORT]"),
        )
    )
    doc.section(
        "§ 1 Tätigkeit und Beginn",
        "Die beschäftigte Person wird im Bereich [FACHBEREICH] eingesetzt. "
        "Aufgaben werden nach Qualifikation und betrieblichem Bedarf übertragen.",
    )
    doc.section(
        "§ 2 Arbeitszeit",
        "Die regelmäßige Wochenarbeitszeit beträgt [STUNDEN] Stunden. Pausen, "
        "Ruhezeiten und Zeiterfassung richten sich nach den geltenden Vorgaben.",
    )
    doc.page()
    doc.section(
        "§ 3 Vergütung",
        "Das monatliche Bruttoentgelt beträgt [BETRAG] EUR. Die Auszahlung erfolgt "
        "unbar zum vereinbarten Fälligkeitstermin.",
    )
    doc.section(
        "§ 4 Urlaub und Arbeitsverhinderung",
        "Der Urlaubsanspruch beträgt [TAGE] Arbeitstage. Eine Verhinderung ist "
        "unverzüglich über den vorgesehenen Meldeweg anzuzeigen.",
    )
    doc.section(
        "§ 5 Vertraulichkeit und Datenschutz",
        "Betriebliche Informationen sowie personenbezogene Daten dürfen nur für "
        "den vorgesehenen Zweck und innerhalb der erteilten Befugnisse verarbeitet werden.",
    )
    doc.section(
        "§ 6 Nebenabreden",
        "Nebenabreden bestehen nicht. Änderungen und Ergänzungen werden nachvollziehbar "
        "dokumentiert und beiden Vertragsseiten zur Verfügung gestellt.",
    )
    doc.page(style="form")
    doc.section(
        "§ 7 Beendigung",
        "Für die Beendigung gelten die gesetzlichen und vertraglich vereinbarten "
        "Fristen. Das Recht zur außerordentlichen Kündigung bleibt unberührt.",
    )
    doc.section(
        "§ 8 Schlussbestimmungen",
        "Sollte eine Bestimmung unwirksam sein, bleibt die Wirksamkeit der übrigen "
        "Bestimmungen unberührt. Maßgeblich ist die dokumentierte Vertragsfassung.",
    )
    doc.paragraph(
        "Die Vertragsseiten bestätigen, den vollständigen Vertrag einschließlich "
        "aller Anlagen erhalten und geprüft zu haben."
    )
    doc.signature_lines(("[ORT, DATUM] Arbeitgeberseite", "[ORT, DATUM] Beschäftigte Person"))
    return _case(
        "arbeitsvertrag",
        title,
        "employment",
        3,
        ("a4", "portrait", "multi_page", "umlauts", "sections", "signature_lines"),
        doc.bytes(),
    )


def _dienstleistungsvertrag() -> GermanDocumentCase:
    title = "Dienstleistungsvertrag"
    doc = _DocumentBuilder(title, "Projektbezogene Leistungen")
    doc.page()
    doc.notice(_SYNTHETIC_NOTICE)
    doc.key_values(
        (
            ("Auftraggebende Seite", "[PARTEI A]"),
            ("Leistungserbringende Seite", "[PARTEI B]"),
            ("Projekt", "[PROJEKTBEZEICHNUNG]"),
            ("Laufzeit", "[BEGINN] bis [ENDE]"),
        )
    )
    doc.section(
        "1. Leistungsgegenstand",
        "Gegenstand sind Konzeption, Umsetzung und Übergabe der in Anlage 1 "
        "beschriebenen Leistungen. Ein bestimmter wirtschaftlicher Erfolg ist nur geschuldet, "
        "wenn dies ausdrücklich als Abnahmekriterium bezeichnet ist.",
    )
    doc.section(
        "2. Mitwirkung",
        "Benötigte Informationen und Freigaben werden rechtzeitig bereitgestellt. "
        "Verzögerungen werden dokumentiert und gemeinsam bewertet.",
    )
    doc.page(style="banner")
    doc.table(
        ("Meilenstein", "Ergebnis", "Fälligkeit", "Status"),
        (
            ("M1", "Konzept", "[DATUM]", "offen"),
            ("M2", "Umsetzung", "[DATUM]", "offen"),
            ("M3", "Abnahme", "[DATUM]", "offen"),
        ),
        (25, 75, 42, 36),
    )
    doc.section(
        "3. Vergütung und Abnahme",
        "Die Vergütung beträgt [BETRAG] EUR zuzüglich anwendbarer Steuern. "
        "Leistungen gelten nach dokumentierter Prüfung und ausdrücklicher Freigabe als abgenommen.",
    )
    doc.section(
        "4. Haftung und Vertraulichkeit",
        "Die Parteien behandeln nicht öffentliche Projektinformationen vertraulich. "
        "Haftung und Gewährleistung richten sich nach den vereinbarten Grenzen.",
    )
    doc.signature_lines(("[DATUM] Partei A", "[DATUM] Partei B"))
    return _case(
        "dienstleistungsvertrag",
        title,
        "services",
        2,
        ("a4", "portrait", "multi_page", "table_layout", "milestones", "signature_lines"),
        doc.bytes(),
    )


def _vertraulichkeitsvereinbarung() -> GermanDocumentCase:
    title = "Vertraulichkeitsvereinbarung"
    doc = _DocumentBuilder(title, "Gegenseitige Geheimhaltungsvereinbarung")
    doc.page(style="banner")
    doc.notice(_SYNTHETIC_NOTICE)
    doc.section(
        "1. Vertrauliche Informationen",
        "Vertraulich sind technische, kaufmännische und organisatorische Informationen, "
        "die als vertraulich gekennzeichnet sind oder deren Schutzbedürftigkeit erkennbar ist.",
    )
    doc.section(
        "2. Zulässige Verwendung",
        "Informationen dürfen ausschließlich zur Prüfung und Durchführung von "
        "[VORHABEN] verwendet und nur befugten Personen zugänglich gemacht werden.",
    )
    doc.section(
        "3. Ausnahmen",
        "Nicht erfasst sind nachweislich bekannte, rechtmäßig von Dritten erhaltene "
        "oder ohne Vertragsverletzung öffentlich gewordene Informationen.",
    )
    doc.page()
    doc.section(
        "4. Schutzmaßnahmen",
        "Die Parteien setzen angemessene technische und organisatorische Maßnahmen ein. "
        "Vorfälle werden unverzüglich über den vereinbarten sicheren Kanal gemeldet.",
    )
    doc.section(
        "5. Rückgabe und Löschung",
        "Nach Zweckfortfall werden Unterlagen zurückgegeben oder nachweisbar gelöscht, "
        "soweit keine gesetzlichen Aufbewahrungspflichten entgegenstehen.",
    )
    doc.section(
        "6. Laufzeit",
        "Die Vertraulichkeitspflicht gilt für [ZEITRAUM] nach Ende der Zusammenarbeit fort.",
    )
    doc.signature_lines(("[DATUM] Partei A", "[DATUM] Partei B"))
    return _case(
        "vertraulichkeitsvereinbarung",
        title,
        "confidentiality",
        2,
        ("a4", "portrait", "multi_page", "dense_text", "umlauts", "signature_lines"),
        doc.bytes(),
    )


def _vollmacht() -> GermanDocumentCase:
    title = "Vollmacht"
    doc = _DocumentBuilder(title, "Begrenzte Vertretungsbefugnis")
    doc.page(style="form")
    doc.notice(_SYNTHETIC_NOTICE)
    doc.key_values(
        (
            ("Vollmachtgebende Stelle", "[PARTEI A]"),
            ("Bevollmächtigte Stelle", "[PARTEI B]"),
            ("Gültig ab", "[DATUM]"),
            ("Gültig bis", "[DATUM]"),
        )
    )
    doc.section(
        "Umfang der Vollmacht",
        "Die bevollmächtigte Stelle darf ausschließlich Erklärungen im Zusammenhang "
        "mit [VORGANG] entgegennehmen und abgeben. Untervollmacht ist nicht gestattet.",
    )
    doc.checkbox("Entgegennahme von Unterlagen", checked=True)
    doc.checkbox("Abgabe verfahrensbezogener Erklärungen", checked=True)
    doc.checkbox("Entgegennahme von Zahlungen", checked=False)
    doc.checkbox("Übertragung der Vollmacht auf Dritte", checked=False)
    doc.paragraph("Die Vollmacht kann jederzeit mit Wirkung für die Zukunft widerrufen werden.")
    doc.signature_lines(("[ORT, DATUM] Vollmachtgebende Stelle", "[DATUM] Bevollmächtigte Stelle"))
    return _case(
        "vollmacht",
        title,
        "authorization",
        1,
        ("a4", "portrait", "single_page", "form_layout", "checkboxes", "signature_lines"),
        doc.bytes(),
    )


def _auftragsverarbeitungsvertrag() -> GermanDocumentCase:
    title = "Vertrag zur Auftragsverarbeitung"
    doc = _DocumentBuilder(title, "Vereinbarung gemäß Art. 28 DSGVO")
    doc.page(style="banner")
    doc.notice(_SYNTHETIC_NOTICE)
    doc.key_values(
        (
            ("Verantwortliche Stelle", "[PARTEI A]"),
            ("Auftragsverarbeitende Stelle", "[PARTEI B]"),
            ("Hauptvertrag", "[REFERENZ]"),
            ("Verarbeitungsdauer", "[ZEITRAUM]"),
        )
    )
    doc.section(
        "1. Gegenstand und Weisungsbindung",
        "Personenbezogene Daten werden nur auf dokumentierte Weisung und ausschließlich "
        "für die in Anlage 1 beschriebenen Zwecke verarbeitet.",
    )
    doc.section(
        "2. Vertraulichkeit",
        "Zugriffsberechtigte Personen sind auf Vertraulichkeit verpflichtet und werden "
        "regelmäßig über ihre Datenschutzpflichten informiert.",
    )
    doc.page()
    doc.section(
        "3. Technische und organisatorische Maßnahmen",
        "Die Maßnahmen berücksichtigen Vertraulichkeit, Integrität, Verfügbarkeit und "
        "Belastbarkeit. Ihre Wirksamkeit wird regelmäßig geprüft und dokumentiert.",
    )
    doc.section(
        "4. Unterauftragsverarbeitung",
        "Weitere Stellen dürfen nur nach dem vereinbarten Genehmigungsverfahren "
        "eingesetzt werden. Änderungen werden vorab nachvollziehbar angekündigt.",
    )
    doc.section(
        "5. Betroffenenrechte und Vorfälle",
        "Anfragen betroffener Personen und Datenschutzverletzungen werden unverzüglich "
        "weitergeleitet. Die verantwortliche Stelle wird angemessen unterstützt.",
    )
    doc.section(
        "6. Rückgabe und Löschung",
        "Nach Abschluss der Leistungen werden Daten nach Wahl zurückgegeben oder gelöscht, "
        "soweit keine rechtliche Aufbewahrungspflicht besteht.",
    )
    doc.page(style="form")
    doc.paragraph("Anlage 1 - Beschreibung der Verarbeitung", bold=True)
    doc.key_values(
        (
            ("Zweck", "[VERARBEITUNGSZWECK]"),
            ("Datenkategorien", "[DATENKATEGORIEN]"),
            ("Personengruppen", "[BETROFFENENGRUPPEN]"),
            ("Löschfrist", "[FRIST ODER KRITERIUM]"),
            ("Verarbeitungsort", "[REGION]"),
        )
    )
    doc.paragraph("Anlage 2 - Kategorien technischer und organisatorischer Maßnahmen", bold=True)
    doc.checkbox("Zugangs- und Berechtigungskontrolle", checked=True)
    doc.checkbox("Verschlüsselung bei Übertragung und Speicherung", checked=True)
    doc.checkbox("Wiederherstellungs- und Sicherungsverfahren", checked=True)
    doc.checkbox("Regelmäßige Wirksamkeitsprüfung", checked=True)
    doc.signature_lines(("[DATUM] Verantwortliche Stelle", "[DATUM] Auftragnehmende Stelle"))
    return _case(
        "auftragsverarbeitungsvertrag",
        title,
        "data_processing",
        3,
        (
            "a4",
            "portrait",
            "multi_page",
            "gdpr_content",
            "form_layout",
            "checkboxes",
            "signature_lines",
        ),
        doc.bytes(),
    )


def _rechnung() -> GermanDocumentCase:
    title = "Rechnung"
    doc = _DocumentBuilder(title, "Fiktive Leistungsabrechnung")
    doc.page(style="banner")
    doc.notice(_SYNTHETIC_NOTICE)
    doc.key_values(
        (
            ("Rechnungsnummer", "[RECHNUNGSNUMMER]"),
            ("Rechnungsdatum", "[DATUM]"),
            ("Leistungszeitraum", "[ZEITRAUM]"),
            ("Kundennummer", "[KUNDENNUMMER]"),
        )
    )
    doc.table(
        ("Pos.", "Beschreibung", "Menge", "Einzelpreis", "Gesamt"),
        (
            ("1", "Beratungsleistung", "8 Std.", "120,00 EUR", "960,00 EUR"),
            ("2", "Dokumentation", "3 Std.", "100,00 EUR", "300,00 EUR"),
            ("3", "Testpauschale", "1", "40,00 EUR", "40,00 EUR"),
        ),
        (14, 76, 22, 33, 33),
    )
    doc.key_values(
        (
            ("Nettobetrag", "1.300,00 EUR"),
            ("Umsatzsteuer [SATZ]", "247,00 EUR"),
            ("Rechnungsbetrag", "1.547,00 EUR"),
        )
    )
    doc.paragraph(
        "Zahlbar bis [DATUM] unter Angabe der Rechnungsnummer. "
        "Zahlungsdaten: [ZAHLUNGSWEG OHNE ECHTE BANKDATEN]."
    )
    return _case(
        "rechnung",
        title,
        "invoice",
        1,
        ("a4", "portrait", "single_page", "table_layout", "numeric_content", "umlauts"),
        doc.bytes(),
    )


def _mietvertrag() -> GermanDocumentCase:
    title = "Mietvertrag"
    doc = _DocumentBuilder(title, "Gewerbliche Testfläche")
    doc.page()
    doc.notice(_SYNTHETIC_NOTICE)
    doc.key_values(
        (
            ("Vermietende Seite", "[PARTEI A]"),
            ("Mietende Seite", "[PARTEI B]"),
            ("Mietobjekt", "[OBJEKTBESCHREIBUNG]"),
            ("Nutzungszweck", "[ZWECK]"),
        )
    )
    doc.section(
        "§ 1 Mieträume und Übergabe",
        "Überlassen werden die in Anlage 1 beschriebenen Räume einschließlich "
        "der dort aufgeführten Ausstattung. Der Zustand wird im Übergabeprotokoll festgehalten.",
    )
    doc.section(
        "§ 2 Mietzeit",
        "Das Mietverhältnis beginnt am [DATUM] und läuft bis [DATUM]. "
        "Verlängerungs- und Kündigungsregeln ergeben sich aus § 7.",
    )
    doc.page()
    doc.section(
        "§ 3 Miete und Nebenkosten",
        "Die monatliche Nettomiete beträgt [BETRAG] EUR. Umlagefähige Nebenkosten "
        "werden nach dem vereinbarten Schlüssel abgerechnet.",
    )
    doc.section(
        "§ 4 Gebrauch und Instandhaltung",
        "Die Räume sind schonend und nur zum vereinbarten Zweck zu nutzen. "
        "Mängel und Schäden werden unverzüglich gemeldet.",
    )
    doc.section(
        "§ 5 Zutritt und Sicherheit",
        "Zutritt erfolgt nach vorheriger Abstimmung, außer bei Gefahr im Verzug. "
        "Schlüssel und Zugangsmittel dürfen nicht unbefugt weitergegeben werden.",
    )
    doc.page(style="form")
    doc.paragraph("Anlage 1 - Flächen- und Ausstattungsübersicht", bold=True)
    doc.table(
        ("Bereich", "Größe", "Ausstattung", "Zustand"),
        (
            ("Raum A", "[QM]", "[AUSSTATTUNG]", "geprüft"),
            ("Raum B", "[QM]", "[AUSSTATTUNG]", "geprüft"),
            ("Nebenfläche", "[QM]", "[AUSSTATTUNG]", "geprüft"),
        ),
        (38, 25, 75, 40),
    )
    doc.section(
        "§ 6 Rückgabe",
        "Bei Vertragsende wird das Mietobjekt geräumt, besenrein und mit sämtlichen "
        "überlassenen Zugangsmitteln zurückgegeben.",
    )
    doc.section(
        "§ 7 Schlussbestimmungen",
        "Änderungen werden in Textform dokumentiert. Gesetzlich zwingende Vorschriften "
        "und das Recht zur außerordentlichen Kündigung bleiben unberührt.",
    )
    doc.signature_lines(("[DATUM] Vermietende Seite", "[DATUM] Mietende Seite"))
    return _case(
        "mietvertrag",
        title,
        "lease",
        3,
        ("a4", "portrait", "multi_page", "table_layout", "legal_sections", "signature_lines"),
        doc.bytes(),
    )


def _kaufvertrag() -> GermanDocumentCase:
    title = "Kaufvertrag"
    doc = _DocumentBuilder(title, "Bewegliche Gegenstände")
    doc.page()
    doc.notice(_SYNTHETIC_NOTICE)
    doc.key_values(
        (
            ("Verkaufende Seite", "[PARTEI A]"),
            ("Kaufende Seite", "[PARTEI B]"),
            ("Kaufpreis", "[BETRAG] EUR"),
            ("Übergabetermin", "[DATUM]"),
        )
    )
    doc.section(
        "1. Kaufgegenstand",
        "Verkauft werden die in Anlage 1 bezeichneten Gegenstände einschließlich "
        "des dort dokumentierten Zubehörs und Zustands.",
    )
    doc.section(
        "2. Zahlung und Eigentumsübergang",
        "Der Kaufpreis ist zum vereinbarten Termin fällig. Das Eigentum geht nach "
        "vollständiger Zahlung und Übergabe auf die kaufende Seite über.",
    )
    doc.section(
        "3. Übergabe und Prüfung",
        "Die kaufende Seite erhält Gelegenheit zur Prüfung. Festgestellte Abweichungen "
        "werden im Übergabeprotokoll dokumentiert.",
    )
    doc.page(orientation="L", style="form")
    doc.paragraph("Anlage 1 - Inventarliste im Querformat", bold=True)
    doc.table(
        ("Position", "Kategorie", "Beschreibung", "Kennzeichen", "Zustand", "Bemerkung"),
        (
            ("1", "Gerät", "[BESCHREIBUNG]", "[INVENTAR-ID]", "funktionsfähig", "-"),
            ("2", "Zubehör", "[BESCHREIBUNG]", "[INVENTAR-ID]", "vollständig", "-"),
            ("3", "Dokument", "[BESCHREIBUNG]", "[REFERENZ]", "übergeben", "-"),
        ),
        (22, 36, 78, 47, 45, 35),
    )
    doc.section(
        "4. Bestätigung",
        "Die Vertragsseiten bestätigen die vollständige Übergabe der aufgeführten "
        "Gegenstände und Unterlagen. Vorbehalte sind in der Tabelle zu vermerken.",
    )
    doc.signature_lines(("[DATUM] Verkaufende Seite", "[DATUM] Kaufende Seite"))
    return _case(
        "kaufvertrag",
        title,
        "purchase",
        2,
        (
            "a4",
            "multi_page",
            "mixed_orientation",
            "landscape_annex",
            "table_layout",
            "signature_lines",
        ),
        doc.bytes(),
    )


def _behoerdenbescheid() -> GermanDocumentCase:
    title = "Behördenbescheid"
    doc = _DocumentBuilder(title, "Fiktiver Verwaltungsakt für technische Tests")
    doc.page(style="formal")
    doc.notice(_SYNTHETIC_NOTICE)
    doc.key_values(
        (
            ("Behörde", "[BEHÖRDE]"),
            ("Aktenzeichen", "[AKTENZEICHEN]"),
            ("Datum", "[DATUM]"),
            ("Betreff", "[VERFAHRENSGEGENSTAND]"),
        )
    )
    doc.section(
        "Entscheidung",
        "Dem Antrag vom [DATUM] wird unter den nachfolgend aufgeführten Bedingungen "
        "stattgegeben. Diese Entscheidung bezieht sich ausschließlich auf [VORGANG].",
    )
    doc.section(
        "Nebenbestimmungen",
        "1. Die Umsetzung ist bis [FRIST] nachzuweisen.\n"
        "2. Änderungen sind der zuständigen Stelle unverzüglich mitzuteilen.\n"
        "3. Weitere gesetzliche Anforderungen bleiben unberührt.",
    )
    doc.page(style="banner")
    doc.section(
        "Begründung",
        "Die eingereichten Unterlagen wurden anhand der im Testfall vorausgesetzten "
        "Kriterien geprüft. Die Voraussetzungen gelten für dieses synthetische Szenario "
        "als erfüllt. Eine Prüfung realer Sachverhalte findet nicht statt.",
    )
    doc.section(
        "Rechtsbehelfsbelehrung",
        "Gegen diesen fiktiven Bescheid kann kein Rechtsbehelf eingelegt werden. "
        "Der Abschnitt dient ausschließlich dazu, mehrzeilige deutsche Verwaltungstexte "
        "und zusammengesetzte Begriffe im PDF-Workflow zu prüfen.",
    )
    doc.section(
        "Hinweise zum Datenschutz",
        "Platzhalter werden nur innerhalb des automatisierten Testlaufs verarbeitet. "
        "Es werden keine echten personenbezogenen Daten verwendet.",
    )
    doc.signature_lines(("[DATUM] Zeichnungsberechtigte Stelle",))
    return _case(
        "behoerdenbescheid",
        title,
        "administrative",
        2,
        ("a4", "portrait", "multi_page", "formal_notice", "dense_text", "umlauts"),
        doc.bytes(),
    )


def _sepa_mandat() -> GermanDocumentCase:
    title = "SEPA-Lastschriftmandat"
    doc = _DocumentBuilder(title, "Formular ohne echte Zahlungs- oder Kontodaten")
    doc.page(style="form")
    doc.notice(_SYNTHETIC_NOTICE)
    doc.key_values(
        (
            ("Zahlungsempfangende Stelle", "[ORGANISATION]"),
            ("Gläubigerkennung", "[GLÄUBIGER-ID]"),
            ("Mandatsreferenz", "[MANDATSREFERENZ]"),
            ("Zahlungspflichtige Stelle", "[PARTEI]"),
            ("IBAN", "[KEINE ECHTE IBAN]"),
            ("BIC", "[KEINE ECHTE BIC]"),
        )
    )
    doc.checkbox("Wiederkehrende Zahlung", checked=True)
    doc.checkbox("Einmalige Zahlung", checked=False)
    doc.section(
        "Mandatstext",
        "Die zahlungspflichtige Stelle ermächtigt die empfangende Stelle, Zahlungen "
        "mittels Lastschrift einzuziehen. Zugleich wird das kontoführende Institut "
        "angewiesen, die gezogenen Lastschriften einzulösen.",
    )
    doc.paragraph(
        "Hinweis: Erstattungs- und Widerspruchsfristen richten sich nach den "
        "Bedingungen des kontoführenden Instituts."
    )
    doc.signature_lines(("[ORT, DATUM]", "[UNTERSCHRIFT]"))
    return _case(
        "sepa-mandat",
        title,
        "payment_authorization",
        1,
        ("a4", "portrait", "single_page", "form_layout", "checkboxes", "placeholder_bank_data"),
        doc.bytes(),
    )


def _datenschutzinformation() -> GermanDocumentCase:
    title = "Datenschutzinformation"
    doc = _DocumentBuilder(title, "Informationen für betroffene Personen")
    doc.page(style="banner")
    doc.notice(_SYNTHETIC_NOTICE)
    doc.section(
        "1. Verantwortliche Stelle",
        "[ORGANISATION UND KONTAKTPLATZHALTER]. Eine datenschutzbezogene Kontaktstelle "
        "ist unter [DATENSCHUTZKONTAKT] erreichbar.",
    )
    doc.section(
        "2. Zwecke und Rechtsgrundlagen",
        "Daten werden für [ZWECKE] auf Grundlage von [RECHTSGRUNDLAGEN] verarbeitet. "
        "Eine weitergehende Verarbeitung wird gesondert bewertet und transparent erläutert.",
    )
    doc.section(
        "3. Kategorien und Herkunft",
        "Verarbeitet werden [DATENKATEGORIEN]. Die Angaben stammen aus [QUELLE] "
        "oder werden im Rahmen des bezeichneten Vorgangs erzeugt.",
    )
    doc.page()
    doc.section(
        "4. Empfangende Stellen und Übermittlungen",
        "Zugriff erhalten nur erforderliche interne oder vertraglich gebundene Stellen. "
        "Übermittlungen in Drittländer werden unter [VORAUSSETZUNGEN] abgesichert.",
    )
    doc.section(
        "5. Speicherdauer",
        "Die Löschung erfolgt nach [FRIST ODER KRITERIUM], sofern keine gesetzlichen "
        "Aufbewahrungspflichten oder berechtigten Nachweisinteressen entgegenstehen.",
    )
    doc.section(
        "6. Rechte betroffener Personen",
        "Je nach Voraussetzungen bestehen Rechte auf Auskunft, Berichtigung, Löschung, "
        "Einschränkung, Datenübertragbarkeit, Widerspruch und Beschwerde.",
    )
    doc.section(
        "7. Automatisierte Entscheidungen",
        "Eine ausschließlich automatisierte Entscheidung mit rechtlicher oder ähnlich "
        "erheblicher Wirkung findet in diesem synthetischen Testfall nicht statt.",
    )
    return _case(
        "datenschutzinformation",
        title,
        "privacy_notice",
        2,
        ("a4", "portrait", "multi_page", "gdpr_content", "dense_text", "umlauts"),
        doc.bytes(),
    )


def _abnahmeprotokoll() -> GermanDocumentCase:
    title = "Abnahmeprotokoll"
    doc = _DocumentBuilder(title, "Prüfung und Übergabe einer Leistung")
    doc.page(style="form")
    doc.notice(_SYNTHETIC_NOTICE)
    doc.key_values(
        (
            ("Projekt", "[PROJEKT]"),
            ("Prüftermin", "[DATUM]"),
            ("Auftraggebende Seite", "[PARTEI A]"),
            ("Auftragnehmende Seite", "[PARTEI B]"),
        )
    )
    doc.table(
        ("Nr.", "Prüfpunkt", "Ergebnis", "Bemerkung"),
        (
            ("1", "Funktionsumfang", "bestanden", "-"),
            ("2", "Dokumentation", "bestanden", "-"),
            ("3", "Berechtigungen", "offen", "[HINWEIS]"),
            ("4", "Datenschutzprüfung", "bestanden", "-"),
        ),
        (15, 73, 35, 55),
    )
    doc.checkbox("Abnahme ohne Vorbehalt", checked=False)
    doc.checkbox("Abnahme mit den dokumentierten Vorbehalten", checked=True)
    doc.checkbox("Abnahme wird zurückgestellt", checked=False)
    doc.paragraph(
        "Offene Punkte werden bis [FRIST] bearbeitet und anschließend nachvollziehbar "
        "bestätigt. Diese Feststellung ist ausschließlich synthetisch."
    )
    doc.signature_lines(("[DATUM] Auftraggebende Seite", "[DATUM] Auftragnehmende Seite"))
    return _case(
        "abnahmeprotokoll",
        title,
        "acceptance",
        1,
        ("a4", "portrait", "single_page", "table_layout", "checkboxes", "signature_lines"),
        doc.bytes(),
    )


def _widerrufsbelehrung() -> GermanDocumentCase:
    title = "Widerrufsbelehrung"
    doc = _DocumentBuilder(title, "Verbraucherinformation als synthetischer Testfall")
    doc.page(style="banner")
    doc.notice(_SYNTHETIC_NOTICE)
    doc.section(
        "Widerrufsrecht",
        "Eine berechtigte Person kann die Vertragserklärung innerhalb von [FRIST] "
        "ohne Angabe von Gründen widerrufen. Die Frist beginnt nach [VORAUSSETZUNG].",
    )
    doc.section(
        "Ausübung des Widerrufs",
        "Zur Ausübung genügt eine eindeutige Erklärung an [KONTAKTPLATZHALTER]. "
        "Das beigefügte Musterformular kann verwendet werden, ist jedoch nicht vorgeschrieben.",
    )
    doc.section(
        "Folgen des Widerrufs",
        "Empfangene Leistungen werden nach den vereinbarten und gesetzlich vorgesehenen "
        "Regeln zurückgewährt. Einzelheiten sind für den realen Einzelfall zu prüfen.",
    )
    doc.paragraph("Muster-Widerrufsformular", bold=True)
    doc.key_values(
        (
            ("An", "[EMPFANGSSTELLE]"),
            ("Gegenstand", "[WARE ODER LEISTUNG]"),
            ("Bestellt am", "[DATUM]"),
            ("Mitteilung", "Hiermit widerrufe ich den bezeichneten Vertrag."),
        )
    )
    doc.signature_lines(("[ORT, DATUM]", "[UNTERSCHRIFT, FALLS ERFORDERLICH]"))
    return _case(
        "widerrufsbelehrung",
        title,
        "consumer_information",
        1,
        ("a4", "portrait", "single_page", "mixed_sections_and_form", "signature_lines"),
        doc.bytes(),
    )


def german_document_cases() -> tuple[GermanDocumentCase, ...]:
    """Build the complete, privacy-safe German PDF corpus."""

    return (
        _arbeitsvertrag(),
        _dienstleistungsvertrag(),
        _vertraulichkeitsvereinbarung(),
        _vollmacht(),
        _auftragsverarbeitungsvertrag(),
        _rechnung(),
        _mietvertrag(),
        _kaufvertrag(),
        _behoerdenbescheid(),
        _sepa_mandat(),
        _datenschutzinformation(),
        _abnahmeprotokoll(),
        _widerrufsbelehrung(),
    )
