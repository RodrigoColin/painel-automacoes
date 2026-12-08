"""
Parser e validação da planilha mensal de excedentes da OYSTR.

Dois layouts aceitos (detectados pelo cabeçalho):

ANTIGO (até nov/2026 — 17 colunas + marca na coluna R):
  A Nome Cliente · B CNPJ/CPF · C Decrição do Serviço (typo é do arquivo
  real) · D Cidade · E Estado · F Situação · G Categoria · H Líquido ·
  I Vigencia Inicial · J Ano Faturamento · K Mes Faturamento · L Codigo do
  servico · M Franquia · N Consumo · O Excedentes · P Valor item excedente ·
  Q Valor total excedentes · R marca (ok/v = já processada à mão, ignorar)

NOVO (dez/2026 em diante — 20 colunas, SEM coluna de marca):
  A ID Busca Faturamento · B Validação do cliente · C Contrato · D Nome
  Cliente · E CNPJ/CPF · F Decrição do Serviço · G Cidade · H Estado ·
  I Situação · J Categoria · K Líquido · L Ano Faturamento · M Mes
  Faturamento · N Codigo do serviço · O Codigo do excedente · P Franquia ·
  Q Consumo · R Excedentes · S Valor item excedente · T Valor total excedentes

No layout NOVO não existe mais a coluna de marca: TODAS as linhas são
processáveis (decisão Rodrigo 2026-12-08 — a base sobe completa, sem
pré-tratar nada à mão). As colunas novas "Contrato" e "Codigo do excedente"
são lidas e guardadas, mas a resolução de contrato/serviço segue vindo do
Omie/De-Para (comportamento validado em novembro); usá-las é melhoria futura.

Regras:
  - Valor da OS = "Valor total excedentes"; nunca recalcular pelo unitário
    (que vem arredondado).
  - Texto em célula numérica e duplicado (CNPJ+código do serviço entre as
    processáveis) viram erro de validação da linha, não do lote inteiro.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import Any


@dataclass(frozen=True)
class _Layout:
    """Mapeia cada campo para o índice da coluna (0-based). `idx` com valor
    None = campo ausente nesse layout. `cabecalhos` são os rótulos
    normalizados validados por posição (a marca, quando existe, não tem
    cabeçalho — é posicional)."""

    nome: str
    cabecalhos: list[str]
    idx: dict[str, int | None]

    @property
    def marca_idx(self) -> int | None:
        return self.idx.get("marca")

    @property
    def largura_dados(self) -> int:
        return len(self.cabecalhos)

    @property
    def largura_total(self) -> int:
        m = self.marca_idx
        return max(self.largura_dados, (m + 1) if m is not None else 0)


_LAYOUT_ANTIGO = _Layout(
    nome="antigo",
    cabecalhos=[
        "nome cliente", "cnpj/cpf", "decricao do servico", "cidade", "estado",
        "situacao", "categoria", "liquido", "vigencia inicial",
        "ano faturamento", "mes faturamento", "codigo do servico", "franquia",
        "consumo", "excedentes", "valor item excedente",
        "valor total excedentes",
    ],
    idx={
        "cliente": 0, "cnpj": 1, "descricao": 2, "cidade": 3, "estado": 4,
        "situacao": 5, "categoria": 6, "liquido": 7, "cod_servico": 11,
        "franquia": 12, "consumo": 13, "excedentes": 14, "valor_unit": 15,
        "valor_total": 16, "marca": 17,
        "contrato": None, "cod_excedente": None,
    },
)

_LAYOUT_NOVO = _Layout(
    nome="novo",
    cabecalhos=[
        "id busca faturamento", "validacao do cliente", "contrato",
        "nome cliente", "cnpj/cpf", "decricao do servico", "cidade", "estado",
        "situacao", "categoria", "liquido", "ano faturamento",
        "mes faturamento", "codigo do servico", "codigo do excedente",
        "franquia", "consumo", "excedentes", "valor item excedente",
        "valor total excedentes",
    ],
    idx={
        "contrato": 2, "cliente": 3, "cnpj": 4, "descricao": 5, "cidade": 6,
        "estado": 7, "situacao": 8, "categoria": 9, "liquido": 10,
        "cod_servico": 13, "cod_excedente": 14, "franquia": 15, "consumo": 16,
        "excedentes": 17, "valor_unit": 18, "valor_total": 19,
        "marca": None,
    },
)

# Detecção pelo rótulo (normalizado) da primeira coluna.
_LAYOUTS_POR_PRIMEIRA = {
    _LAYOUT_ANTIGO.cabecalhos[0]: _LAYOUT_ANTIGO,
    _LAYOUT_NOVO.cabecalhos[0]: _LAYOUT_NOVO,
}


def _norm(texto: Any) -> str:
    s = str(texto or "").strip().lower()
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


@dataclass
class LinhaPlanilha:
    linha: int                      # nº da linha no xlsx (1-based, como no Excel)
    cliente: str = ""
    cnpj: str = ""                  # como veio (com máscara)
    descricao: str = ""
    cidade: str = ""
    estado: str = ""
    situacao: str = ""
    categoria: str = ""             # "RPA Recorrente" / "Presto Recorrente" / "Execução Unica"
    liquido: Decimal | None = None
    cod_servico: str = ""           # código humano do serviço recorrente (ex. "5573")
    franquia: Decimal | None = None
    consumo: Decimal | None = None
    excedentes: Decimal | None = None
    valor_unit: Decimal | None = None
    valor_total: Decimal | None = None
    marca: str = ""                 # coluna de marca (só layout antigo)
    # Colunas novas do layout dez/2026 (guardadas; ainda não usadas na
    # resolução, que segue vindo do Omie/De-Para).
    numero_contrato_planilha: str = ""   # coluna "Contrato"
    cod_excedente_planilha: str = ""     # coluna "Codigo do excedente"
    erros: list[str] = field(default_factory=list)

    @property
    def processavel(self) -> bool:
        return not self.marca

    @property
    def cnpj_digitos(self) -> str:
        return "".join(c for c in self.cnpj if c.isdigit())

    @property
    def execucao_unica(self) -> bool:
        return "unica" in _norm(self.categoria)


@dataclass
class PlanilhaLida:
    linhas: list[LinhaPlanilha]
    erros_estrutura: list[str]      # problema no arquivo inteiro (cabeçalho etc.)

    @property
    def processaveis(self) -> list[LinhaPlanilha]:
        return [l for l in self.linhas if l.processavel]

    @property
    def ignoradas(self) -> list[LinhaPlanilha]:
        return [l for l in self.linhas if not l.processavel]


def _decimal(valor: Any, rotulo: str, erros: list[str]) -> Decimal | None:
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    if isinstance(valor, bool):
        erros.append(f"{rotulo}: valor não numérico ({valor!r})")
        return None
    try:
        if isinstance(valor, str):
            texto = valor.strip().replace(".", "").replace(",", ".") \
                if "," in valor else valor.strip()
            return Decimal(texto)
        return Decimal(str(valor))
    except (InvalidOperation, ValueError):
        erros.append(f"{rotulo}: valor não numérico ({valor!r})")
        return None


def _detectar_layout(cabecalho: tuple) -> tuple[_Layout | None, list[str]]:
    """Escolhe o layout pela 1ª coluna e valida o cabeçalho inteiro contra
    ele. Devolve (layout, erros_estrutura)."""
    lidos = [_norm(c) for c in cabecalho]
    primeiro = lidos[0] if lidos else ""
    layout = _LAYOUTS_POR_PRIMEIRA.get(primeiro)
    if layout is None:
        aceitos = " ou ".join(f'"{c}"' for c in _LAYOUTS_POR_PRIMEIRA)
        return None, [
            f'Cabeçalho não reconhecido: coluna A = "{primeiro}" '
            f"(esperado {aceitos})."
        ]
    erros: list[str] = []
    for i, esperado in enumerate(layout.cabecalhos):
        lido = lidos[i] if i < len(lidos) else ""
        if lido != esperado:
            erros.append(
                f"Coluna {chr(ord('A') + i)}: esperado \"{esperado}\", "
                f"veio \"{lido}\"."
            )
    return (layout if not erros else None), erros


def ler(conteudo: bytes) -> PlanilhaLida:
    """Lê o xlsx (bytes) e devolve as linhas com validação por linha."""
    from openpyxl import load_workbook

    wb = load_workbook(BytesIO(conteudo), data_only=True, read_only=True)
    ws = wb.worksheets[0]
    iterador = ws.iter_rows(values_only=True)

    try:
        cabecalho = next(iterador)
    except StopIteration:
        return PlanilhaLida([], ["Planilha vazia."])

    layout, erros_estrutura = _detectar_layout(cabecalho)
    if erros_estrutura or layout is None:
        return PlanilhaLida([], erros_estrutura)

    def cel(v: list, campo: str):
        i = layout.idx.get(campo)
        return v[i] if i is not None and i < len(v) else None

    linhas: list[LinhaPlanilha] = []
    for num, valores in enumerate(iterador, start=2):
        v = list(valores) + [None] * (layout.largura_total - len(valores))
        if all(c is None or str(c).strip() == ""
               for c in v[:layout.largura_dados]):
            continue  # linha totalmente vazia
        erros: list[str] = []
        marca = cel(v, "marca")
        # "N/D" / "N/A" / "-" na coluna Contrato = sem contrato informado:
        # trata como vazio (cai no heurístico de resolução, não vira exceção
        # "contrato N/D não está ativo"). Caso real ROCHA, 08/12.
        contrato_planilha = str(cel(v, "contrato") or "").strip().removesuffix(".0")
        if contrato_planilha.upper() in {"N/D", "N/A", "-", "ND", "NA"}:
            contrato_planilha = ""
        linha = LinhaPlanilha(
            linha=num,
            cliente=str(cel(v, "cliente") or "").strip(),
            cnpj=str(cel(v, "cnpj") or "").strip(),
            descricao=str(cel(v, "descricao") or "").strip(),
            cidade=str(cel(v, "cidade") or "").strip(),
            estado=str(cel(v, "estado") or "").strip(),
            situacao=str(cel(v, "situacao") or "").strip(),
            categoria=str(cel(v, "categoria") or "").strip(),
            liquido=_decimal(cel(v, "liquido"), "Líquido", erros),
            cod_servico=str(cel(v, "cod_servico") or "").strip().removesuffix(".0"),
            franquia=_decimal(cel(v, "franquia"), "Franquia", erros),
            consumo=_decimal(cel(v, "consumo"), "Consumo", erros),
            excedentes=_decimal(cel(v, "excedentes"), "Excedentes", erros),
            valor_unit=_decimal(cel(v, "valor_unit"), "Valor item excedente", erros),
            valor_total=_decimal(cel(v, "valor_total"), "Valor total excedentes", erros),
            marca=str(marca or "").strip(),
            numero_contrato_planilha=contrato_planilha,
            cod_excedente_planilha=str(cel(v, "cod_excedente") or "").strip().removesuffix(".0"),
            erros=erros,
        )
        if linha.processavel:
            if not linha.cnpj_digitos:
                erros.append("CNPJ/CPF vazio ou inválido.")
            if not linha.cod_servico:
                erros.append("Código do serviço vazio.")
            if linha.valor_total is None:
                erros.append("Valor total excedentes vazio.")
            elif linha.valor_total <= 0:
                erros.append(f"Valor total excedentes não positivo ({linha.valor_total}).")
        linhas.append(linha)

    # Duplicado = mesmo CNPJ + código de serviço entre as processáveis.
    vistos: dict[tuple[str, str], int] = {}
    for linha in linhas:
        if not linha.processavel:
            continue
        chave = (linha.cnpj_digitos, linha.cod_servico)
        if chave in vistos:
            linha.erros.append(
                f"Duplicada: mesmo CNPJ e serviço da linha {vistos[chave]}."
            )
        else:
            vistos[chave] = linha.linha

    return PlanilhaLida(linhas, [])
