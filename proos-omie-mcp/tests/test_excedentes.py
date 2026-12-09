"""Testes do modulo de excedentes — sem rede, sem API Omie.

Os casos de vencimento vem do gabarito real de novembro/2026
("Plano OS Excedentes novembro.26.xlsx", validado a mao pelo Rodrigo):
plano montado em 11/11/2026, competencia 2026-11.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from omie_mcp.excedentes import criacao, plano as plano_mod, vencimento  # noqa: E402
from omie_mcp.excedentes.depara import MapeamentoExcedente  # noqa: E402
from omie_mcp.excedentes.planilha import LinhaPlanilha, PlanilhaLida, ler  # noqa: E402
from omie_mcp.excedentes.resolucao import (  # noqa: E402
    ContratoResumo, DetalheCliente, DetalheContrato, ItemContrato, OsExistente,
)
from omie_mcp.excedentes.vencimento import RegraContrato  # noqa: E402

HOJE = date(2026, 11, 11)
COMP = (2026, 11)


# ------------------------------- vencimento ------------------------------- #

def _calc(regra: RegraContrato):
    return vencimento.calcular(HOJE, COMP, regra)


def test_venc_dia_util_fica():
    v = _calc(RegraContrato(dia_fixo=25))
    assert v.data == date(2026, 11, 25) and v.regra is None


def test_venc_passou_vira_tres_uteis():
    # ARAUZ: contrato vence 05/11, ja passou -> 12, 13, 16/11.
    v = _calc(RegraContrato(dia_fixo=5))
    assert v.data == date(2026, 11, 16)
    assert "05/11" in v.regra and "3 dias úteis" in v.regra


def test_venc_ate_dois_dias_tambem_vira_tres_uteis():
    # 13/11 esta a 2 dias de 11/11 — tambem cai na regra.
    v = _calc(RegraContrato(dia_fixo=13))
    assert v.data == date(2026, 11, 16) and "13/11" in v.regra


def test_venc_domingo_posterga():
    v = _calc(RegraContrato(dia_fixo=15))  # 15/11: domingo E feriado
    assert v.data == date(2026, 11, 16) and "postergado" in v.regra


def test_venc_feriado_nacional_posterga():
    # 20/11 (Consciencia Negra) cai numa sexta em 2026.
    v = _calc(RegraContrato(dia_fixo=20))
    assert v.data == date(2026, 11, 23) and "20/11" in v.regra


def test_venc_sabado_antecipa_quando_contrato_manda():
    v = _calc(RegraContrato(dia_fixo=28, postergar=False, antecipar=True))
    assert v.data == date(2026, 11, 27) and "antecipado" in v.regra


def test_venc_sabado_posterga_por_padrao():
    v = _calc(RegraContrato(dia_fixo=28))
    assert v.data == date(2026, 11, 30)


def test_venc_proximo_mes():
    # Contrato cobra no mes seguinte: 05/12 (sabado) -> 07/12.
    v = _calc(RegraContrato(dia_fixo=5, proximo_mes=True))
    assert v.data == date(2026, 12, 7) and "05/12" in v.regra


def test_venc_sem_contrato():
    v = vencimento.calcular(HOJE, COMP, None)
    assert v.data == date(2026, 11, 16) and "sem contrato" in v.regra


def test_venc_dia20_fatura_no_proprio_mes():
    # Regra 18/11: contrato com FATURAMENTO dia 20 → excedente vence no dia
    # 20 do PRÓPRIO mês, ignorando a regra do contrato (que empurraria para
    # o mês seguinte). 20/11/2026 é feriado+sexta → posterga p/ 23/11 (seg).
    from omie_mcp.excedentes import vencimento as venc

    regra = venc.regra_efetiva(RegraContrato(
        dia_fixo=5, dia_faturamento=20, proximo_mes=True))
    v = venc.calcular(date(2026, 11, 2), (2026, 11), regra)
    assert v.data == date(2026, 11, 23)


def test_venc_dia20_posterga_quando_nao_util():
    # 20/12/2026 é domingo → posterga p/ 21/12 (segunda).
    from omie_mcp.excedentes import vencimento as venc

    regra = venc.regra_efetiva(RegraContrato(dia_faturamento=20))
    v = venc.calcular(date(2026, 12, 1), (2026, 12), regra)
    assert v.data == date(2026, 12, 21)


def test_venc_dia20_perto_vira_tres_uteis():
    # Guarda existente: dia 20 já passou/≤2 dias na data do processamento →
    # hoje + 3 dias úteis (18/11 qua → 24/11 ter, pulando o feriado 20/11).
    from omie_mcp.excedentes import vencimento as venc

    regra = venc.regra_efetiva(RegraContrato(dia_faturamento=20))
    v = venc.calcular(date(2026, 11, 18), (2026, 11), regra)
    assert v.data == date(2026, 11, 24)


def test_venc_regra_efetiva_nao_mexe_nos_outros_dias():
    from omie_mcp.excedentes import vencimento as venc

    regra = RegraContrato(dia_fixo=5, dia_faturamento=1, proximo_mes=True)
    assert venc.regra_efetiva(regra) == regra
    assert venc.regra_efetiva(None) is None


def test_dias_uteis_pulam_feriado():
    # 18/11/2026 (qua) + 3 uteis = 19, 23 (20 e feriado, 21-22 fds), 24.
    assert vencimento.somar_dias_uteis(date(2026, 11, 18), 3) == date(2026, 11, 24)


# -------------------------------- planilha -------------------------------- #

_CABECALHO = [
    "Nome Cliente", "CNPJ/CPF", "Decrição do Serviço", "Cidade", "Estado",
    "Situação", "Categoria", "Líquido", "Vigencia Inicial", "Ano Faturamento",
    "Mes Faturamento", "Codigo do serviço", "Franquia", "Consumo",
    "Excedentes", "Valor item excedente", "Valor total excedentes", None,
]


def _xlsx(linhas: list[list]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(_CABECALHO)
    for linha in linhas:
        ws.append(linha)
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _linha_ok(marca=None, cnpj="05.417.802/0001-15", cod="5573", total=1503.15):
    return ["ARAUZ", cnpj, "Tribunais - Intimações", "Curitiba", "PR",
            "NFS-e Autorizada", "RPA Recorrente", 3359.49, "2015-10-22",
            2026, "Outubro", cod, 5500, 8233, 2733, 0.55, total, marca]


def test_planilha_le_e_separa_marcadas():
    lida = ler(_xlsx([_linha_ok(), _linha_ok(marca="ok", cod="9999")]))
    assert not lida.erros_estrutura
    assert len(lida.processaveis) == 1 and len(lida.ignoradas) == 1
    linha = lida.processaveis[0]
    assert linha.valor_total == Decimal("1503.15")
    assert linha.cnpj_digitos == "05417802000115"
    assert not linha.erros


def test_planilha_texto_em_celula_numerica():
    linha = _linha_ok(total="abc")
    lida = ler(_xlsx([linha]))
    assert any("não numérico" in e for e in lida.processaveis[0].erros)


def test_planilha_duplicada():
    lida = ler(_xlsx([_linha_ok(), _linha_ok()]))
    assert any("Duplicada" in e for e in lida.processaveis[1].erros)
    assert not lida.processaveis[0].erros


def test_planilha_cabecalho_errado():
    from openpyxl import Workbook

    wb = Workbook()
    wb.active.append(["Coluna errada"])
    buffer = BytesIO()
    wb.save(buffer)
    assert ler(buffer.getvalue()).erros_estrutura


# -------------------- planilha: layout NOVO (dez/2026) -------------------- #

_CABECALHO_NOVO = [
    "ID Busca Faturamento", "Validação do cliente", "Contrato",
    "Nome Cliente", "CNPJ/CPF", "Decrição do Serviço", "Cidade", "Estado",
    "Situação", "Categoria", "Líquido", "Ano Faturamento", "Mes Faturamento",
    "Codigo do serviço", "Codigo do excedente", "Franquia", "Consumo",
    "Excedentes", "Valor item excedente", "Valor total excedentes",
]


def _xlsx_novo(linhas: list[list]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(_CABECALHO_NOVO)
    for linha in linhas:
        ws.append(linha)
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _linha_nova(cnpj="05.417.802/0001-15", cod="5573", cod_exc="4185",
                contrato="6", total=682):
    # A ID · B validação · C Contrato · D Nome · E CNPJ · F Descrição ·
    # G Cidade · H Estado · I Situação · J Categoria · K Líquido ·
    # L Ano · M Mês · N cod serv · O cod exc · P Franquia · Q Consumo ·
    # R Excedentes · S valor unit · T valor total.
    return [None, f"{cnpj}_{cod}", contrato, "ARAUZ", cnpj,
            "Tribunais - Intimações", "Curitiba", "PR", "NFS-e Autorizada",
            "RPA Recorrente", 3359.49, 2026, "Novembro", cod, cod_exc,
            5500, 6740, 1240, 0.55, total]


def test_planilha_novo_template_le_tudo_sem_marca():
    # Layout novo não tem coluna de marca → tudo processável.
    lida = ler(_xlsx_novo([_linha_nova(), _linha_nova(cnpj="81.908.543/0001-03",
                                                      cod="7291", cod_exc="7457",
                                                      contrato="12", total=1437.65)]))
    assert not lida.erros_estrutura
    assert len(lida.processaveis) == 2 and len(lida.ignoradas) == 0
    l0 = lida.processaveis[0]
    assert l0.cliente == "ARAUZ"
    assert l0.cnpj_digitos == "05417802000115"
    assert l0.cod_servico == "5573"
    assert l0.valor_total == Decimal("682")
    # colunas novas guardadas (ainda não usadas na resolução)
    assert l0.numero_contrato_planilha == "6"
    assert l0.cod_excedente_planilha == "4185"
    assert not l0.erros


def test_planilha_novo_template_valida_por_linha():
    # Erros de validação de linha seguem funcionando no layout novo.
    lida = ler(_xlsx_novo([
        _linha_nova(total="abc"),                       # não numérico
        _linha_nova(cnpj="", cod="9999"),               # CNPJ vazio
    ]))
    assert not lida.erros_estrutura
    assert any("não numérico" in e for e in lida.processaveis[0].erros)
    assert any("CNPJ" in e for e in lida.processaveis[1].erros)


def test_planilha_novo_template_contrato_nd_vira_vazio():
    # col C = "N/D"/"N/A"/"-" é "sem contrato informado" → vazio (cai no
    # heurístico, não vira exceção "contrato N/D não está ativo"). Caso ROCHA.
    for placeholder in ("N/D", "N/A", "-", "n/d"):
        lida = ler(_xlsx_novo([_linha_nova(contrato=placeholder)]))
        assert lida.processaveis[0].numero_contrato_planilha == ""
    # número de verdade segue preservado
    lida = ler(_xlsx_novo([_linha_nova(contrato="157")]))
    assert lida.processaveis[0].numero_contrato_planilha == "157"


def test_planilha_antigo_continua_valendo():
    # Regressão: o layout antigo (com marca) não pode quebrar.
    lida = ler(_xlsx([_linha_ok(), _linha_ok(marca="ok", cod="9999")]))
    assert not lida.erros_estrutura
    assert len(lida.processaveis) == 1 and len(lida.ignoradas) == 1


# ------------------------------ plano (fake) ------------------------------ #

class FonteFake:
    """So os metodos que plano.montar usa; dados sinteticos."""

    def __init__(self, os_existentes: set[str] = frozenset()):
        self.os_existentes = set(os_existentes)
        self.consultas_os_individuais = 0
        self.listagens_os = 0
        self.contrato = ContratoResumo(
            n_cod_ctr=1860490808, numero="6", n_cod_cli=1835264895,
            situacao="10",
            itens=[ItemContrato(n_cod_servico=2174029316,
                                valor_total=Decimal("3359.49"))],
            regra_venc=RegraContrato(dia_fixo=5),
        )
        self.contratos_extra: list = []  # outros contratos (cliente ou dia-2)
        self.clientes_por_cnpj = {"05417802000115": 1835264895}

    async def cliente_por_cnpj(self, cnpj):
        return self.clientes_por_cnpj.get(cnpj)

    async def contratos_ativos_do_cliente(self, n_cod_cli):
        return [c for c in await self.contratos_do_cliente(n_cod_cli) if c.ativo]

    async def contratos_do_cliente(self, n_cod_cli):
        return [c for c in [self.contrato] + self.contratos_extra
                if c.n_cod_cli == n_cod_cli]

    async def contratos_dia2_ativos(self):
        return [c for c in [self.contrato] + self.contratos_extra
                if c.ativo and c.fatura_no_contrato]

    async def consultar_contrato(self, n_cod_ctr):
        return DetalheContrato(
            email_envio="financeiro@arauz.com.br", categoria=None,
            n_cod_cc=123, cidade_prest="CURITIBA (PR)",
            regra_venc=self.contrato.regra_venc, numero="6")

    async def consultar_cliente(self, n_cod_cli):
        return DetalheCliente(email="adm@cliente.com", cidade="CURITIBA",
                              estado="PR", nome="CLIENTE EXEMPLO LTDA")

    async def os_existente(self, codigo):
        self.consultas_os_individuais += 1
        if codigo in self.os_existentes:
            return OsExistente(n_cod_os=111, numero="20019", etapa="50")
        return None

    async def os_por_codigo_no_periodo(self, data_de, data_ate):
        self.listagens_os += 1
        return {c: OsExistente(n_cod_os=111, numero="20019", etapa="50")
                for c in self.os_existentes}


DE_PARA = {
    "5573": MapeamentoExcedente(
        cod_recorrente="5573", n_cod_serv_recorrente=2174029316,
        cod_excedente="4185", descricao_excedente="... - Excedentes",
        n_cod_serv_excedente=2174029906, categoria_excedente="1.01.02",
        status="automatico"),
}


def _planilha_sintetica(**kw) -> PlanilhaLida:
    linha = LinhaPlanilha(
        linha=2, cliente="ARAUZ", cnpj="05.417.802/0001-15",
        descricao="Tribunais - Intimações", categoria="RPA Recorrente",
        liquido=Decimal("3359.49"), cod_servico="5573",
        valor_total=Decimal("1503.15"), **kw)
    return PlanilhaLida([linha], [])


def _montar(planilha: PlanilhaLida, fonte=None):
    return asyncio.run(plano_mod.montar(
        fonte or FonteFake(), planilha, DE_PARA, "202611", hoje=HOJE))


def test_plano_linha_ok():
    plano = _montar(_planilha_sintetica())
    [linha] = plano.linhas
    assert linha.status == "ok"
    assert linha.codigo_int_os == "EXC-202611-6"
    assert linha.n_cod_ctr == 1860490808
    assert linha.email_envio == "financeiro@arauz.com.br"
    assert linha.venc_final == date(2026, 11, 16)  # 05/11 passou -> +3 uteis
    assert linha.avisos == []
    assert plano.resumo()["os_a_criar"] == 1


def test_plano_liquido_divergente_nao_gera_aviso():
    # Líquido da planilha ≠ valor do item no contrato não é relevante
    # (decisão Rodrigo 2026-11-13): a verificação foi removida, não há aviso.
    planilha = _planilha_sintetica()
    planilha.linhas[0].liquido = Decimal("9999.99")
    plano = _montar(planilha)
    [linha] = plano.linhas
    assert linha.status == "ok"
    assert linha.avisos == []


def test_plano_execucao_unica_e_excecao():
    planilha = _planilha_sintetica()
    planilha.linhas[0].categoria = "Execução Unica"
    plano = _montar(planilha)
    [linha] = plano.linhas
    assert linha.status == "excecao"
    assert "Execução Única" in linha.excecao_motivo
    # resolucao assistida: cliente e e-mail ja vem resolvidos para a tela
    assert linha.n_cod_cli == 1835264895


def test_plano_sem_de_para_e_excecao():
    planilha = _planilha_sintetica()
    planilha.linhas[0].cod_servico = "0000"
    plano = _montar(planilha)
    assert plano.linhas[0].status == "excecao"
    assert "sem De/Para" in plano.linhas[0].excecao_motivo


def test_plano_os_ja_existe():
    plano = _montar(_planilha_sintetica(), FonteFake({"EXC-202611-6"}))
    [linha] = plano.linhas
    assert linha.status == "ja_existe"
    assert linha.os_existente_numero == "20019"


def test_plano_excecao_recupera_os_de_contrato_cancelado():
    # Caso real MONTRONI (nov/2026): contrato cancelado DEPOIS da OS criada.
    # O reenvio não pode duplicar: a exceção vira "ja_existe" pelo código do
    # contrato cancelado.
    fonte = FonteFake({"EXC-202611-6"})
    fonte.contrato = ContratoResumo(
        n_cod_ctr=1860490808, numero="6", n_cod_cli=1835264895,
        situacao="99",  # cancelado
        itens=[ItemContrato(n_cod_servico=2174029316, valor_total=None)],
        regra_venc=RegraContrato(dia_fixo=5))
    plano = _montar(_planilha_sintetica(), fonte)
    [linha] = plano.linhas
    assert linha.status == "ja_existe"
    assert linha.codigo_int_os == "EXC-202611-6"
    assert linha.numero_contrato == "6" and linha.os_existente_numero == "20019"


def test_plano_dia2_fatura_no_contrato_incluir():
    # Contrato dia de faturamento 2 → fatura no contrato; serviço de excedente
    # ainda NÃO está no contrato → ação "incluir".
    fonte = FonteFake()
    fonte.contrato = ContratoResumo(
        n_cod_ctr=1860490808, numero="6", n_cod_cli=1835264895, situacao="10",
        n_dia_fat=2,
        itens=[ItemContrato(n_cod_servico=2174029316, valor_total=Decimal("3359.49"))],
        regra_venc=RegraContrato(dia_fixo=5))
    plano = _montar(_planilha_sintetica(), fonte)
    [linha] = plano.linhas
    assert linha.status == "ok"
    assert linha.forma_faturamento == "contrato"
    assert linha.contrato_acao == "incluir"
    assert linha.codigo_int_os is None       # não vira OS
    assert plano.resumo()["os_a_criar"] == 0
    assert plano.resumo()["contrato_linhas"] == 1


def test_plano_dia2_atualiza_quando_servico_ja_no_contrato():
    # Excedente (nCodServ 2174029906) já é um item do contrato → "atualizar".
    fonte = FonteFake()
    fonte.contrato = ContratoResumo(
        n_cod_ctr=1860490808, numero="6", n_cod_cli=1835264895, situacao="10",
        n_dia_fat=2,
        itens=[ItemContrato(n_cod_servico=2174029316, valor_total=Decimal("3359.49")),
               ItemContrato(n_cod_servico=2174029906, valor_total=Decimal("900.00"))],
        regra_venc=RegraContrato(dia_fixo=5))
    plano = _montar(_planilha_sintetica(), fonte)
    [linha] = plano.linhas
    assert linha.forma_faturamento == "contrato"
    assert linha.contrato_acao == "atualizar"
    assert linha.contrato_valor_atual == Decimal("900.00")
    assert linha.n_cod_serv == 2174029906


def test_plano_dia2_manter_quando_valor_igual():
    # Excedente já está no contrato com o MESMO valor da base → "manter":
    # nada será enviado ao Omie (pedido do Rodrigo 17/11, reprocesso de nov).
    fonte = FonteFake()
    fonte.contrato = ContratoResumo(
        n_cod_ctr=1860490808, numero="6", n_cod_cli=1835264895, situacao="10",
        n_dia_fat=2,
        itens=[ItemContrato(n_cod_servico=2174029316, valor_total=Decimal("3359.49")),
               ItemContrato(n_cod_servico=2174029906, valor_total=Decimal("1503.15"))],
        regra_venc=RegraContrato(dia_fixo=5))
    plano = _montar(_planilha_sintetica(), fonte)
    [linha] = plano.linhas
    assert linha.forma_faturamento == "contrato"
    assert linha.contrato_acao == "manter"
    assert linha.contrato_valor_atual == Decimal("1503.15")


def test_plano_exclusao_contrato_na_previa():
    # Contrato dia-2 tem o excedente da base (2174029906) E um excedente
    # ANTIGO (2174029999) que não vem na base → a prévia deve listar o antigo
    # como "a remover do contrato".
    fonte = FonteFake()
    fonte.contrato = ContratoResumo(
        n_cod_ctr=1860490808, numero="6", n_cod_cli=1835264895, situacao="10",
        n_dia_fat=2,
        itens=[
            ItemContrato(n_cod_servico=2174029316, valor_total=Decimal("3359.49")),
            ItemContrato(n_cod_servico=2174029906, valor_total=Decimal("900")),
            ItemContrato(n_cod_servico=2174029999, valor_total=Decimal("77")),
        ],
        regra_venc=RegraContrato(dia_fixo=5))
    # De/Para do teste precisa conhecer 2174029999 como excedente p/ saber que
    # é "excedente" (do contrário não entra no conjunto servs_excedente).
    de_para = dict(DE_PARA)
    de_para["9999"] = MapeamentoExcedente(
        cod_recorrente="9999", n_cod_serv_recorrente=2174029998,
        cod_excedente="x", descricao_excedente="Antigo - Excedente",
        n_cod_serv_excedente=2174029999, categoria_excedente="1.01.02",
        status="automatico")
    plano = asyncio.run(plano_mod.montar(
        fonte, _planilha_sintetica(), de_para, "202611", hoje=HOJE))
    [exc] = plano.contrato_exclusoes
    assert exc["n_cod_serv"] == 2174029999
    assert exc["valor_atual"] == "77"
    assert exc["desc_excedente"] == "Antigo - Excedente"
    assert plano.resumo()["exclusoes_contrato"] == plano.contrato_exclusoes


def test_plano_dia1_continua_os():
    # Dia de faturamento != 2 segue o fluxo de OS.
    plano = _montar(_planilha_sintetica())  # FonteFake padrão: n_dia_fat=0
    [linha] = plano.linhas
    assert linha.forma_faturamento == "os"
    assert linha.codigo_int_os == "EXC-202611-6"


def test_contrato_reconciliar_inclui_atualiza_exclui():
    from omie_mcp.excedentes import contrato as ctr

    # Contrato já tem o excedente 2174030038 (900) e um "velho" 2174029999
    # (fora da base). Base traz 2174030038=123.45 (atualizar) e
    # 2174030044=50 (incluir). Esperado: atualiza um, inclui outro, exclui o
    # velho.
    SERVS = {2174030038, 2174029999, 2174030044}

    class ClienteContrato:
        def __init__(self):
            self.chamadas = []

        async def call(self, modulo, chamada, params):
            self.chamadas.append((chamada, params))
            if chamada == "ConsultarContrato":
                return {"contratoCadastro": {"itensContrato": [
                    {"itemCabecalho": {"codItem": 10, "seq": 1, "codServico": 5500, "valorUnit": 1}},
                    {"itemCabecalho": {"codItem": 11, "seq": 2, "codServico": 2174030038, "valorUnit": 900}},
                    {"itemCabecalho": {"codItem": 12, "seq": 3, "codServico": 2174029999, "valorUnit": 70}},
                ]}}
            return {"cDescStatus": "ok"}

    base = [
        ctr.ItemExcedenteBase(linha_id=1, n_cod_serv=2174030038,
                              valor=Decimal("123.45"), categoria="1.01.02",
                              cod_int_item="EXC-202611-2174030038"),
        ctr.ItemExcedenteBase(linha_id=2, n_cod_serv=2174030044,
                              valor=Decimal("50"), categoria="1.01.02",
                              cod_int_item="EXC-202611-2174030044"),
    ]
    cliente = ClienteContrato()
    r = asyncio.run(ctr.reconciliar(cliente, 999, "C-1", base, SERVS, log=lambda t: None))
    assert r.ok
    assert r.atualizados == [1] and r.incluidos == [2] and r.excluidos == 1

    alterar = [p for ch, p in cliente.chamadas if ch == "AlterarContrato"][0]
    itens = alterar["itensContrato"]
    # item atualizado referencia codItem 11; incluído usa codIntItem novo
    atualizado = next(i for i in itens if i["itemCabecalho"].get("codItem") == 11)
    incluido = next(i for i in itens if i["itemCabecalho"].get("codIntItem"))
    assert atualizado["itemCabecalho"]["valorUnit"] == 123.45
    assert incluido["itemCabecalho"]["codServico"] == 2174030044
    assert incluido["itemCabecalho"]["seq"] == 4   # max_seq(3)+1
    # o item "velho" 2174029999 (codItem 12) é excluído
    excluir = [p for ch, p in cliente.chamadas if ch == "ExcluirItem"][0]
    assert excluir["ItensExclusao"] == [{"codItem": 12}]


def test_contrato_reconciliar_mantem_valor_igual():
    from omie_mcp.excedentes import contrato as ctr

    # Base 2174030038=900 e o contrato JÁ tem 900 → nenhuma escrita no Omie
    # (só o ConsultarContrato), e a linha sai como "mantida". Vale mesmo que
    # o plano tenha dito "atualizar": a checagem é com dado fresco.
    class ClienteContrato:
        def __init__(self):
            self.chamadas = []

        async def call(self, modulo, chamada, params):
            self.chamadas.append(chamada)
            if chamada == "ConsultarContrato":
                return {"contratoCadastro": {"itensContrato": [
                    {"itemCabecalho": {"codItem": 11, "seq": 2,
                                       "codServico": 2174030038, "valorUnit": 900}},
                ]}}
            raise AssertionError(f"não devia chamar {chamada}")

    base = [ctr.ItemExcedenteBase(
        linha_id=1, n_cod_serv=2174030038, valor=Decimal("900"),
        categoria="1.01.02", cod_int_item="EXC-202611-2174030038")]
    cliente = ClienteContrato()
    r = asyncio.run(ctr.reconciliar(cliente, 999, "C-1", base,
                                    {2174030038}, log=lambda t: None))
    assert r.ok
    assert r.mantidos == [1]
    assert r.atualizados == [] and r.incluidos == [] and r.excluidos == 0
    assert cliente.chamadas == ["ConsultarContrato"]


def test_worker_contrato_sem_mudanca_pula_api():
    from caixa.excedentes_worker import _contrato_sem_mudanca

    assert _contrato_sem_mudanca(["manter", "manter"], tem_exclusao=False)
    # Qualquer item a mudar, exclusão prevista ou lista vazia → reconcilia.
    assert not _contrato_sem_mudanca(["manter", "atualizar"], tem_exclusao=False)
    assert not _contrato_sem_mudanca(["manter"], tem_exclusao=True)
    assert not _contrato_sem_mudanca([], tem_exclusao=False)
    assert not _contrato_sem_mudanca([None, "manter"], tem_exclusao=False)


def test_plano_contrato_unico_vincula_sozinho():
    # Regra 17/11: cliente com UM contrato ativo vincula mesmo sem o serviço
    # recorrente entre os itens (extras tipo captcha não são itens de
    # contrato). Antes isso era exceção "contrato não identificado".
    fonte = FonteFake()
    fonte.contrato = ContratoResumo(
        n_cod_ctr=1, numero="294", n_cod_cli=1835264895, situacao="10",
        itens=[ItemContrato(n_cod_servico=999, valor_total=None)],
        regra_venc=RegraContrato())
    plano = _montar(_planilha_sintetica(), fonte)
    [linha] = plano.linhas
    assert linha.status == "ok"
    assert linha.numero_contrato == "294"
    assert "vinculado ao único contrato ativo" in linha.avisos
    assert linha.codigo_int_os == "EXC-202611-294"


def test_plano_contrato_nao_identificado_com_varios():
    # Mais de um contrato ativo e nenhum contém o recorrente → decisão do
    # analista, com os candidatos detalhados p/ o seletor da tela.
    fonte = FonteFake()
    fonte.contrato = ContratoResumo(
        n_cod_ctr=1, numero="294", n_cod_cli=1835264895, situacao="10",
        itens=[ItemContrato(n_cod_servico=999, valor_total=None)],
        regra_venc=RegraContrato())
    fonte.contratos_extra = [ContratoResumo(
        n_cod_ctr=2, numero="300", n_cod_cli=1835264895, situacao="10",
        n_dia_fat=2, itens=[], regra_venc=RegraContrato())]
    plano = _montar(_planilha_sintetica(), fonte)
    [linha] = plano.linhas
    assert linha.status == "excecao"
    assert "contrato não identificado (294,300)" in linha.excecao_motivo
    assert {c["numero"] for c in linha.candidatos_detalhe} == {"294", "300"}
    detalhe_300 = next(c for c in linha.candidatos_detalhe if c["numero"] == "300")
    assert detalhe_300 == {"numero": "300", "n_cod_ctr": 2, "n_dia_fat": 2}


def test_plano_dia20_os_vence_no_proprio_mes():
    # Integração: contrato dia-20 → forma OS com vencimento 20 do mês da
    # competência (postergado p/ 23/11 pois 20/11/2026 é feriado+sexta).
    fonte = FonteFake()
    fonte.contrato = ContratoResumo(
        n_cod_ctr=1860490808, numero="6", n_cod_cli=1835264895, situacao="10",
        n_dia_fat=20,
        itens=[ItemContrato(n_cod_servico=2174029316,
                            valor_total=Decimal("3359.49"))],
        regra_venc=RegraContrato(dia_fixo=5, dia_faturamento=20,
                                 proximo_mes=True))
    plano = _montar(_planilha_sintetica(), fonte)
    [linha] = plano.linhas
    assert linha.forma_faturamento == "os"
    assert linha.venc_final == date(2026, 11, 23)


def test_plano_varredura_poupa_cliente_com_linha_marcada():
    # Coluna R marcada = "já tratei à mão": cliente com linha marcada fica
    # fora da limpeza total (caso real 18/11: upload com dia-2 marcados
    # gerou 25 falsos positivos de remoção).
    fonte = FonteFake()
    fonte.clientes_por_cnpj["99887766000155"] = 999
    fonte.contratos_extra = [ContratoResumo(
        n_cod_ctr=777, numero="777", n_cod_cli=999, situacao="10", n_dia_fat=2,
        itens=[ItemContrato(n_cod_servico=2174029906, valor_total=Decimal("50"))],
        regra_venc=RegraContrato())]
    planilha = _planilha_sintetica()
    planilha.linhas.append(LinhaPlanilha(
        linha=99, cliente="OUTRO CLIENTE", cnpj="99.887.766/0001-55",
        descricao="Pacote X", categoria="RPA Recorrente",
        cod_servico="5573", valor_total=Decimal("10"), marca="X"))
    plano = asyncio.run(plano_mod.montar(
        fonte, planilha, DE_PARA, "202611", hoje=HOJE))
    assert plano.contrato_exclusoes == []
    assert plano.resumo()["linhas_ignoradas"] == 1


def test_plano_varredura_dia2_fora_da_base():
    # Contrato dia-2 de OUTRO cliente, fora da base, com item de excedente
    # conhecido → prévia lista a limpeza total (sem_base).
    fonte = FonteFake()
    fonte.contratos_extra = [ContratoResumo(
        n_cod_ctr=777, numero="777", n_cod_cli=999, situacao="10", n_dia_fat=2,
        itens=[ItemContrato(n_cod_servico=2174029906, valor_total=Decimal("50")),
               ItemContrato(n_cod_servico=555, valor_total=Decimal("99"))],
        regra_venc=RegraContrato())]
    plano = _montar(_planilha_sintetica(), fonte)
    [exc] = plano.contrato_exclusoes
    assert exc["n_cod_ctr"] == 777
    assert exc["sem_base"] is True
    assert exc["n_cod_serv"] == 2174029906  # o item 555 (não excedente) fica
    assert exc["valor_atual"] == "50"
    # nome resolvido por nCodCli (não vem no ListarContratos) → o card mostra o
    # cliente em vez de só "contrato 777".
    assert exc["cliente"] == "CLIENTE EXEMPLO LTDA"


def test_plano_roteia_pelo_contrato_da_planilha():
    # Template dez/2026: a col C manda. Cliente com DOIS contratos ativos
    # contendo o serviço recorrente → o heurístico sozinho fica ambíguo
    # (exceção); com o contrato da planilha, roteia direto pro número citado.
    fonte = FonteFake()
    fonte.contratos_extra = [ContratoResumo(
        n_cod_ctr=2222, numero="99", n_cod_cli=1835264895, situacao="10",
        n_dia_fat=1, itens=[ItemContrato(n_cod_servico=2174029316,
                                         valor_total=Decimal("100"))],
        regra_venc=RegraContrato(dia_fixo=5))]
    # sem col C → ambíguo → exceção (prova que é a col C que resolve).
    [amb] = _montar(_planilha_sintetica(), fonte).linhas
    assert amb.status == "excecao" and "não identificado" in amb.excecao_motivo
    # com col C="99" → roteia pro contrato 99.
    [linha] = _montar(_planilha_sintetica(numero_contrato_planilha="99"),
                      fonte).linhas
    assert linha.status == "ok"
    assert linha.n_cod_ctr == 2222 and linha.numero_contrato == "99"


def test_plano_col_c_roteia_e_protege_da_limpeza():
    # Contrato dia-2 citado na col C é roteado (atualiza) e NÃO entra na
    # varredura — contraste com test_plano_varredura_dia2_fora_da_base, onde
    # o MESMO 777 sem citação vira exclusão sem_base.
    fonte = FonteFake()
    fonte.clientes_por_cnpj["99887766000155"] = 999
    fonte.contratos_extra = [ContratoResumo(
        n_cod_ctr=777, numero="777", n_cod_cli=999, situacao="10", n_dia_fat=2,
        itens=[ItemContrato(n_cod_servico=2174029906, valor_total=Decimal("50"))],
        regra_venc=RegraContrato())]
    planilha = _planilha_sintetica()
    planilha.linhas.append(LinhaPlanilha(
        linha=99, cliente="OUTRO", cnpj="99.887.766/0001-55",
        categoria="RPA Recorrente", cod_servico="5573",
        valor_total=Decimal("10"), numero_contrato_planilha="777"))
    plano = asyncio.run(plano_mod.montar(
        fonte, planilha, DE_PARA, "202611", hoje=HOJE))
    assert plano.contrato_exclusoes == []          # 777 citado → protegido
    citada = next(l for l in plano.linhas if l.origem.linha == 99)
    assert citada.forma_faturamento == "contrato" and citada.n_cod_ctr == 777
    assert citada.contrato_acao == "atualizar"


def test_plano_contrato_da_planilha_inativo_vira_excecao():
    # col C aponta pra um contrato que não está ativo no cliente → exceção
    # clara (o analista decide), em vez de cair no heurístico silenciosamente.
    [linha] = _montar(_planilha_sintetica(numero_contrato_planilha="999")).linhas
    assert linha.status == "excecao"
    assert "999" in linha.excecao_motivo and "não está ativo" in linha.excecao_motivo


def test_worker_contratos_varridos():
    from caixa.excedentes_worker import _contratos_varridos

    exclusoes = [
        {"n_cod_ctr": 1, "numero_contrato": "10", "sem_base": True},
        {"n_cod_ctr": 2, "numero_contrato": "20"},  # parcial: não é varredura
        {"n_cod_ctr": 3, "numero_contrato": "30", "sem_base": True},
        {"n_cod_ctr": 4, "numero_contrato": "40", "sem_base": True},
    ]
    # 3 já tem linha na base; a seleção não inclui o 4 (desmarcado no card).
    v = _contratos_varridos(exclusoes, ja_na_base={3},
                            selecao={"oss": [], "contratos": [1, 2, 3]})
    assert v == {1: "10"}
    # Sem seleção gravada (lote antigo): todos os sem_base fora da base.
    v = _contratos_varridos(exclusoes, set(), None)
    assert v == {1: "10", 3: "30", 4: "40"}


def test_contrato_reconciliar_base_vazia_so_remove():
    from omie_mcp.excedentes import contrato as ctr

    # Varredura: base vazia → remove só os itens de excedente, preserva o
    # recorrente, nenhum AlterarContrato.
    class ClienteContrato:
        def __init__(self):
            self.chamadas = []

        async def call(self, modulo, chamada, params):
            self.chamadas.append((chamada, params))
            if chamada == "ConsultarContrato":
                return {"contratoCadastro": {"itensContrato": [
                    {"itemCabecalho": {"codItem": 10, "seq": 1,
                                       "codServico": 5500, "valorUnit": 1000}},
                    {"itemCabecalho": {"codItem": 12, "seq": 2,
                                       "codServico": 2174029999, "valorUnit": 70}},
                ]}}
            return {"cDescStatus": "ok"}

    cliente = ClienteContrato()
    r = asyncio.run(ctr.reconciliar(cliente, 999, "C-1", [], {2174029999},
                                    log=lambda t: None))
    assert r.ok and r.excluidos == 1
    assert r.atualizados == [] and r.incluidos == [] and r.mantidos == []
    assert [c for c, _ in cliente.chamadas] == ["ConsultarContrato", "ExcluirItem"]
    assert cliente.chamadas[1][1]["ItensExclusao"] == [{"codItem": 12}]


# -------------------------------- criacao --------------------------------- #

def _os(com_contrato=True):
    return criacao.OsParaCriar(
        c_cod_int_os="EXC-202611-6" if com_contrato else "EXC-202611-05417802000115",
        n_cod_cli=1835264895,
        n_cod_ctr=1860490808 if com_contrato else None,
        numero_contrato="6" if com_contrato else None,
        categoria="1.01.02", n_cod_cc=123, cidade_prest="CURITIBA (PR)",
        vencimento=date(2026, 11, 16), previsao=date(2026, 11, 16),
        email_envio="financeiro@arauz.com.br",
        itens=[criacao.ItemOS(linha_id=1, n_cod_servico=2174029906,
                              valor_total=Decimal("1503.15"),
                              categoria="1.01.02")],
    )


def test_payload_incluir_os():
    payload = criacao.montar_payload(_os())
    cab = payload["Cabecalho"]
    assert cab["cEtapa"] == "50" and cab["cCodParc"] == "999"
    assert cab["cCodIntOS"] == "EXC-202611-6" and cab["nCodCtr"] == 1860490808
    info = payload["InformacoesAdicionais"]
    assert info["cNumContrato"] == "6" and info["cCodCateg"] == "1.01.02"
    assert "cDadosAdicNF" not in info          # regra dura da skill
    assert payload["Email"]["cEnvBoleto"] == "S" and payload["Email"]["cEnvPix"] == "N"
    [parc] = payload["Parcelas"]
    assert parc["dDtVenc"] == "16/11/2026"
    [serv] = payload["ServicosPrestados"]
    assert serv["nValUnit"] == 1503.15 and serv["nQtde"] == 1
    assert "cDadosAdicItem" not in serv


def test_payload_sem_contrato_omite_vinculo():
    payload = criacao.montar_payload(_os(com_contrato=False))
    assert "nCodCtr" not in payload["Cabecalho"]
    assert "cNumContrato" not in payload["InformacoesAdicionais"]


class ClienteFake:
    def __init__(self):
        self.chamadas = []

    async def call(self, modulo, chamada, params):
        self.chamadas.append((modulo, chamada, params))
        return {"nCodOS": 555, "cNumOS": "20100"}


def test_criar_pula_os_existente():
    cliente = ClienteFake()

    class FonteExistente(FonteFake):
        async def os_existente(self, codigo):
            return OsExistente(n_cod_os=111, numero="20019", etapa="50")

    [r] = asyncio.run(criacao.criar(cliente, FonteExistente(), [_os()], log=lambda t: None))
    assert r.status == "ja_existia" and r.n_cod_os == 111
    assert cliente.chamadas == []  # nenhum IncluirOS disparado


def test_criar_os_nova():
    cliente = ClienteFake()
    [r] = asyncio.run(criacao.criar(cliente, FonteFake(), [_os()], log=lambda t: None))
    assert r.status == "criada" and r.n_cod_os == 555 and r.numero_os == "20100"
    [(modulo, chamada, _)] = cliente.chamadas
    assert (modulo, chamada) == ("servicos/os", "IncluirOS")


def test_criar_sequencial_nao_usa_concorrencia():
    # Inclusão no Omie é sequencial: criar() chama IncluirOS uma de cada vez,
    # nunca em paralelo (concorrência de inclusão gera bloqueio de 30 min).
    ordem = []

    class ClienteOrdem:
        def __init__(self):
            self.seq = 0

        async def call(self, modulo, chamada, params):
            self.seq += 1
            ordem.append(("inicio", self.seq))
            await asyncio.sleep(0)  # cede o loop: se houvesse paralelismo, intercalaria
            ordem.append(("fim", self.seq))
            return {"nCodOS": 100 + self.seq, "cNumOS": str(self.seq)}

    oss = [_os(), _os(), _os()]
    asyncio.run(criacao.criar(ClienteOrdem(), FonteFake(), oss, log=lambda t: None))
    # Cada criação fecha (inicio->fim) antes da próxima começar.
    assert ordem == [("inicio", 1), ("fim", 1), ("inicio", 2), ("fim", 2),
                     ("inicio", 3), ("fim", 3)]


def test_criar_usa_lote_de_existentes_sem_consultaros_individual():
    # Retomada: com o lote `existentes` (os_por_codigo_no_periodo), a criação
    # NÃO faz ConsultarOS por OS — era isso que re-consumia a cota do Omie e
    # re-disparava o bloqueio de 30 min quando a criação parava no meio
    # (incidente 09/12/2026).
    existentes = {"EXC-202611-6": OsExistente(n_cod_os=111, numero="20019",
                                              etapa="50")}
    # OS já no lote → ja_existia, sem IncluirOS e sem ConsultarOS individual.
    cliente = ClienteFake()
    fonte = FonteFake()
    [r] = asyncio.run(criacao.criar(cliente, fonte, [_os()], log=lambda t: None,
                                    existentes=existentes))
    assert r.status == "ja_existia" and r.n_cod_os == 111
    assert cliente.chamadas == []
    assert fonte.consultas_os_individuais == 0

    # OS nova (fora do lote) → IncluirOS, ainda sem ConsultarOS individual.
    cliente2 = ClienteFake()
    fonte2 = FonteFake()
    [r2] = asyncio.run(criacao.criar(cliente2, fonte2, [_os()], log=lambda t: None,
                                     existentes={}))
    assert r2.status == "criada"
    assert fonte2.consultas_os_individuais == 0
    [(modulo, chamada, _)] = cliente2.chamadas
    assert (modulo, chamada) == ("servicos/os", "IncluirOS")


def _linha_worker(**kw):
    # layout da query de processar_criacao (_montar_oss lê por índice)
    base = [10, 124, 1835266, None, None, 2174029908, "1.01.02", None,
            "CURITIBA (PR)", date(2026, 11, 18), "x@y.com",
            Decimal("504"), "resolvida", None, "EXC-202611-14803071000137"]
    for i, v in kw.items():
        base[int(i)] = v
    return base


def test_worker_os_sem_contrato_usa_nccc_padrao():
    from caixa.excedentes_worker import _montar_oss

    linha = _linha_worker()  # n_cod_ctr=None, n_cod_cc=None (sem contrato)
    [os_] = _montar_oss([linha], date(2026, 11, 18), n_cod_cc_padrao=1628924843)
    assert os_.n_cod_ctr is None
    assert os_.n_cod_cc == 1628924843  # herdou o padrão da empresa
    assert criacao.montar_payload(os_)["InformacoesAdicionais"]["nCodCC"] == 1628924843


def test_worker_sem_contrato_e_sem_padrao_falha_cedo():
    from caixa.excedentes_worker import _montar_oss
    import pytest

    linha = _linha_worker()
    with pytest.raises(ValueError, match="nCodCC"):
        _montar_oss([linha], date(2026, 11, 18), n_cod_cc_padrao=None)


def test_plano_emite_progresso_na_etapa():
    # As fases longas gravam "etapa:atual/total" — vira contador e barra na
    # tela. Planilha de 1 linha → 1/1 nas duas fases com contador.
    etapas: list[str] = []
    asyncio.run(plano_mod.montar(
        FonteFake(), _planilha_sintetica(), DE_PARA, "202611", hoje=HOJE,
        etapa=etapas.append))
    assert "clientes_contratos:1/1" in etapas
    assert "detalhes_contratos:1/1" in etapas


def test_plano_idempotencia_por_listagem_unica():
    # Reprocessar a planilha NUNCA pode consultar OS uma a uma: a regra do
    # Omie de "mesmo id em 60s" transforma o reprocessamento em 10 erros
    # seguidos e bloqueio de 30 min (caso real 17/11/2026). A idempotência
    # do plano é por UMA listagem do período, casada localmente.
    fonte = FonteFake(os_existentes={"EXC-202611-6"})
    plano = _montar(_planilha_sintetica(), fonte)
    [linha] = plano.linhas
    assert linha.status == "ja_existe"
    assert linha.os_existente_numero == "20019"
    assert fonte.consultas_os_individuais == 0
    assert fonte.listagens_os == 1


def test_selecao_ausente_cria_tudo():
    from caixa.excedentes_worker import _normalizar_selecao

    assert _normalizar_selecao(None) is None
    assert _normalizar_selecao("lixo") is None
    assert _normalizar_selecao([1, 2]) is None


def test_selecao_normaliza_listas():
    from caixa.excedentes_worker import _normalizar_selecao

    s = _normalizar_selecao({"oss": ["EXC-202612-10", 123],
                             "contratos": ["2561581329", 861]})
    assert s == {"oss": ["EXC-202612-10", "123"],
                 "contratos": [2561581329, 861]}


def test_selecao_vazia_e_valida_e_malformada_vira_tudo():
    from caixa.excedentes_worker import _normalizar_selecao

    # Lista vazia = analista desmarcou tudo daquela forma: nada é criado.
    s = _normalizar_selecao({"oss": [], "contratos": []})
    assert s == {"oss": [], "contratos": []}
    # Chave malformada (não-lista ou item inconversível) = sem filtro.
    s = _normalizar_selecao({"oss": "EXC-1", "contratos": [{"x": 1}]})
    assert s == {"oss": None, "contratos": None}


def test_criar_bloqueio_para_a_rodada():
    # OmieBloqueioError (consumo indevido) NÃO vira "falha" da linha: propaga
    # para a rodada inteira parar — insistir reinicia o prazo de 30 min.
    from omie_mcp.client import OmieBloqueioError

    class ClienteBloqueia:
        async def call(self, modulo, chamada, params):
            raise OmieBloqueioError("API bloqueada por consumo indevido.")

    import pytest
    with pytest.raises(OmieBloqueioError):
        asyncio.run(criacao.criar(ClienteBloqueia(), FonteFake(), [_os()],
                                  log=lambda t: None))
