import asyncio
import io
import os
import re
import subprocess
import sys
from urllib.parse import quote, quote_plus, urljoin

import pandas as pd
import streamlit as st
from playwright.async_api import async_playwright

st.set_page_config(
    page_title="Comparador de Preços de Livros",
    page_icon="📚",
    layout="wide",
)


def obter_executavel_chromium():
    """Usa o Chromium nativo do sistema Linux se estiver instalado via packages.txt."""
    caminhos = ["/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome"]
    for caminho in caminhos:
        if os.path.exists(caminho):
            return caminho
    return None


@st.cache_resource
def garantir_navegador():
    if not obter_executavel_chromium():
        try:
            subprocess.run(
                [sys.executable, "-m", "playwright", "install", "chromium"],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except Exception:
            pass


garantir_navegador()


def limpar_preco(texto):
    if not texto:
        return None
    match = re.search(r"(\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2})", texto)
    if not match:
        return None
    valor = match.group(1).replace(".", "").replace(",", ".")
    try:
        return float(valor)
    except ValueError:
        return None


def extrair_precos_bloco(texto):
    if not texto:
        return []
    sem_parcelas = re.sub(
        r"\d+\s*x\s*(?:de\s*)?R\$\s*[\d.,]+", "", texto, flags=re.IGNORECASE
    )
    encontrados = re.findall(r"R\$\s*(\d{1,3}(?:\.\d{3})*,\d{2})", sem_parcelas)
    valores = []
    for item in encontrados:
        num = limpar_preco(item)
        if num and num > 5.0:
            valores.append(num)
    return valores


def montar_resultado(loja, titulo, preco_atual, preco_antigo, link):
    em_promocao = bool(preco_antigo and preco_atual and preco_antigo > preco_atual)
    return {
        "Loja": loja,
        "Título": " ".join(titulo.split()),
        "Preço Atual (R$)": preco_atual,
        "Preço Original (R$)": preco_antigo if em_promocao else preco_atual,
        "Em Promoção?": "Sim" if em_promocao else "Não",
        "Link": link,
    }


async def rolar_pagina(page):
    for _ in range(3):
        await page.evaluate("window.scrollBy(0, 800)")
        await page.wait_for_timeout(500)


async def extrair_por_links_produto(page, nome_loja, filtro_url, limite=10):
    brutos = await page.evaluate(
        """({ limite, filtroUrl }) => {
            const vistos = new Set();
            const itens = [];
            const regexPreco = /R\\$\\s*\\d{1,3}(?:\\.\\d{3})*,\\d{2}/;
            const regexUiInvalida = /^(ordenar\\s*por|relev[aâ]ncia|filtrar|comprar|adicionar|ver\\s*mais|esgotado|indispon[ií]vel)/i;

            const ehLinkProduto = (href) => {
                if (!href || href.startsWith('javascript:') || href.includes('#')) return false;
                if (/login|conta|carrinho|favoritos|institucional|politica|atendimento|ajuda|busca\\?/i.test(href)) return false;
                let u;
                try {
                    u = new URL(href);
                    if (u.pathname === '/' || u.pathname.length < 4) return false;
                } catch (e) {
                    return false;
                }
                if (filtroUrl === 'endsWith:/p') {
                    return u.pathname.toLowerCase().endsWith('/p');
                }
                if (filtroUrl && !href.toLowerCase().includes(filtroUrl.toLowerCase())) {
                    return false;
                }
                return true;
            };

            const todosLinks = Array.from(document.querySelectorAll('a[href]')).filter(a => {
                if (a.closest('header, nav, footer')) return false;
                return ehLinkProduto(a.href);
            });

            for (const linkEl of todosLinks) {
                const linkPrincipal = linkEl.href;
                const chave = linkPrincipal.split('?')[0];
                if (vistos.has(chave)) continue;

                let card = linkEl;
                let cardEscolhido = null;

                for (let nivel = 0; nivel < 6 && card; nivel++) {
                    if (card.matches('body, main, header, nav, footer')) break;

                    const linksNoBloco = Array.from(card.querySelectorAll('a[href]')).filter(a => ehLinkProduto(a.href));
                    const produtosUnicos = new Set(linksNoBloco.map(a => a.href.split('?')[0]));

                    if (produtosUnicos.size > 1) break;

                    const txtBloco = card.innerText || '';
                    if (regexPreco.test(txtBloco)) {
                        cardEscolhido = card;
                        break;
                    }
                    card = card.parentElement;
                }

                if (!cardEscolhido) continue;

                let titulo = '';
                const fontesTitulo = [
                    ...Array.from(cardEscolhido.querySelectorAll('a[href]')).filter(a => a.href.split('?')[0] === chave),
                    ...Array.from(cardEscolhido.querySelectorAll('h1, h2, h3, h4, [class*="productBrand" i], [class*="productName" i], [class*="nome" i]'))
                ];

                for (const el of fontesTitulo) {
                    const txt = (el.getAttribute('title') || el.innerText || '').trim().split('\\n')[0].trim();
                    if (
                        txt.length > titulo.length &&
                        txt.length <= 180 &&
                        !regexPreco.test(txt) &&
                        !regexUiInvalida.test(txt)
                    ) {
                        titulo = txt;
                    }
                }

                if (titulo.length < 4) {
                    const img = cardEscolhido.querySelector('img[alt]');
                    if (img) {
                        const altTxt = (img.alt || '').trim();
                        if (altTxt.length >= 4 && !regexUiInvalida.test(altTxt)) {
                            titulo = altTxt;
                        }
                    }
                }

                if (titulo.length < 4 || regexUiInvalida.test(titulo)) continue;

                vistos.add(chave);
                itens.push({
                    titulo: titulo,
                    link: linkPrincipal,
                    texto: cardEscolhido.innerText || ''
                });

                if (itens.length >= limite * 2) break;
            }
            return itens;
        }""",
        {"limite": limite, "filtroUrl": filtro_url},
    )

    resultados = []
    for item in brutos:
        precos = extrair_precos_bloco(item["texto"])
        if not precos:
            continue

        if len(precos) >= 2:
            preco_antigo = max(precos)
            preco_atual = min(precos)
        else:
            preco_atual = precos[0]
            preco_antigo = None

        resultados.append(
            montar_resultado(nome_loja, item["titulo"], preco_atual, preco_antigo, item["link"])
        )
        if len(resultados) >= limite:
            break

    return resultados


async def buscar_amazon(page, termo, limite=10):
    url = f"https://www.amazon.com.br/s?k={quote_plus(termo)}"
    await page.goto(url, wait_until="domcontentloaded", timeout=30000)

    try:
        await page.wait_for_selector('div[data-component-type="s-search-result"]', timeout=10000)
    except Exception:
        pass

    cards = page.locator('div[data-component-type="s-search-result"]')
    total = await cards.count()
    resultados = []

    for i in range(total):
        if len(resultados) >= limite:
            break

        item = cards.nth(i)
        titulo_el = item.locator("h2 span").first
        if await titulo_el.count() == 0:
            continue

        titulo = await titulo_el.inner_text()
        link_el = item.locator("a:has(h2), h2 a").first
        href = await link_el.get_attribute("href") if await link_el.count() > 0 else ""
        link_produto = urljoin("https://www.amazon.com.br", href) if href else url

        atual_loc = item.locator('.a-price:not([data-a-strike="true"]) .a-offscreen').first
        preco_atual = limpar_preco(await atual_loc.inner_text()) if await atual_loc.count() > 0 else None

        antigo_loc = item.locator('.a-price[data-a-strike="true"] .a-offscreen').first
        preco_antigo = limpar_preco(await antigo_loc.inner_text()) if await antigo_loc.count() > 0 else None

        if preco_atual:
            resultados.append(
                montar_resultado("Amazon Brasil", titulo, preco_atual, preco_antigo, link_produto)
            )

    return resultados


async def buscar_travessa(page, termo, limite=10):
    await page.goto("https://www.travessa.com.br/", wait_until="domcontentloaded", timeout=30000)
    await page.wait_for_timeout(1500)
    await page.keyboard.press("Escape")

    campo = page.locator(
        'input[id*="busca" i]:visible, input[name*="busca" i]:visible, input[placeholder*="busca" i]:visible, input[placeholder*="pesquis" i]:visible, header input[type="text"]:visible'
    ).first

    if await campo.count() > 0:
        await campo.fill(termo, timeout=10000)
        await campo.press("Enter", timeout=10000)
        try:
            await page.wait_for_url(
                lambda u: u.rstrip("/") != "https://www.travessa.com.br", timeout=10000
            )
        except Exception:
            pass

    if page.url.rstrip("/") == "https://www.travessa.com.br":
        return []

    await page.wait_for_timeout(2000)
    await rolar_pagina(page)
    return await extrair_por_links_produto(
        page, "Livraria da Travessa", filtro_url="/artigo/", limite=limite
    )


async def buscar_leitura(page, termo, limite=10):
    url = f"https://leitura.com.br/index.php?route=product/search&search={quote_plus(termo)}"
    await page.goto(url, wait_until="domcontentloaded", timeout=30000)

    try:
        await page.wait_for_selector('a[href*="/produto/"]', timeout=10000)
    except Exception:
        pass

    await rolar_pagina(page)
    return await extrair_por_links_produto(
        page, "Livraria Leitura", filtro_url="/produto/", limite=limite
    )


async def buscar_vila(page, termo, limite=10):
    termo_codificado = quote(termo)
    url = f"https://www.livrariadavila.com.br/{termo_codificado}?_q={termo_codificado}&map=ft"
    await page.goto(url, wait_until="domcontentloaded", timeout=30000)

    try:
        await page.wait_for_selector('a[href$="/p"]', timeout=12000)
    except Exception:
        pass

    await page.wait_for_timeout(1500)
    await rolar_pagina(page)
    return await extrair_por_links_produto(
        page, "Livraria da Vila", filtro_url="endsWith:/p", limite=limite
    )


async def executar_buscas(termo_busca, lojas_escolhidas, ofertas_por_loja, barra_progresso, texto_status):
    mapa_buscadores = {
        "Amazon Brasil": buscar_amazon,
        "Livraria da Travessa": buscar_travessa,
        "Livraria Leitura": buscar_leitura,
        "Livraria da Vila": buscar_vila,
    }

    todos_resultados = []
    logs = []
    total_etapas = len(lojas_escolhidas)
    executavel_sistema = obter_executavel_chromium()

    opcoes_launch = {
        "headless": True,
        "args": [
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--no-zygote",
            "--single-process",
            "--disable-blink-features=AutomationControlled",
        ],
    }
    if executavel_sistema:
        opcoes_launch["executable_path"] = executavel_sistema

    async with async_playwright() as p:
        browser = await p.chromium.launch(**opcoes_launch)

        try:
            context = await browser.new_context(
                locale="pt-BR",
                timezone_id="America/Sao_Paulo",
                viewport={"width": 1280, "height": 720},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/132.0.0.0 Safari/537.36"
                ),
            )
            await context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
            )

            await context.route(
                "**/*",
                lambda route: route.abort()
                if route.request.resource_type in ["image", "media", "font"]
                else route.continue_(),
            )

            for idx, nome_loja in enumerate(lojas_escolhidas):
                texto_status.info(f"Consultando **{nome_loja}** ({idx + 1}/{total_etapas})...")
                funcao_busca = mapa_buscadores[nome_loja]
                page = await context.new_page()
                try:
                    lista_loja = await funcao_busca(page, termo_busca, limite=ofertas_por_loja)
                    if lista_loja:
                        logs.append(f"✔ {nome_loja}: {len(lista_loja)} oferta(s)")
                        todos_resultados.extend(lista_loja)
                    else:
                        logs.append(f"✖ {nome_loja}: nenhuma oferta encontrada")
                except Exception as e:
                    logs.append(f"✖ {nome_loja}: erro ({type(e).__name__})")
                finally:
                    await page.close()

                barra_progresso.progress((idx + 1) / total_etapas)
                await asyncio.sleep(0.8)
        finally:
            await browser.close()

    df = pd.DataFrame(todos_resultados)
    if not df.empty:
        df["Desconto (%)"] = (
            ((df["Preço Original (R$)"] - df["Preço Atual (R$)"]) / df["Preço Original (R$)"])
            * 100
        ).round(1)
        df = df.sort_values(by="Preço Atual (R$)", ascending=True).reset_index(drop=True)

    return df, logs


# ================= INTERFACE DO PAINEL STREAMLIT =================

st.title("📚 Comparador de Preços e Promoções de Livros")
st.caption("Pesquisa em tempo real na Amazon Brasil, Livraria da Travessa, Livraria Leitura e Livraria da Vila.")

with st.sidebar:
    st.header("Configurações da Busca")
    lojas_selecionadas = st.multiselect(
        "Lojas para consultar:",
        ["Amazon Brasil", "Livraria da Travessa", "Livraria Leitura", "Livraria da Vila"],
        default=["Amazon Brasil", "Livraria da Travessa", "Livraria Leitura", "Livraria da Vila"],
    )
    limite_ofertas = st.slider("Máximo de resultados por loja:", min_value=1, max_value=15, value=10)
    apenas_promocao = st.checkbox("Mostrar apenas livros em promoção", value=False)
    filtro_exato = st.checkbox("Filtrar apenas títulos que contenham o termo buscado", value=False)

with st.form("form_busca"):
    col_input, col_btn = st.columns([4, 1])
    with col_input:
        termo = st.text_input(
            "Digite o nome do livro, série, autor ou ISBN:",
            placeholder="Ex.: O Filho de Netuno, Percy Jackson, 9788535914849...",
            label_visibility="collapsed",
        )
    with col_btn:
        pesquisar = st.form_submit_button("🔍 Pesquisar", use_container_width=True, type="primary")

if pesquisar:
    if not termo.strip():
        st.warning("Digite o nome de um livro ou ISBN antes de pesquisar.")
    elif not lojas_selecionadas:
        st.warning("Selecione pelo menos uma loja na barra lateral.")
    else:
        barra = st.progress(0)
        status = st.empty()

        df_resultado, logs_execucao = asyncio.run(
            executar_buscas(termo.strip(), lojas_selecionadas, limite_ofertas, barra, status)
        )

        status.empty()
        barra.empty()
        st.session_state["df_livros"] = df_resultado
        st.session_state["termo_buscado"] = termo.strip()
        st.session_state["logs_lojas"] = logs_execucao

if "df_livros" in st.session_state:
    df_exibir = st.session_state["df_livros"].copy()

    with st.expander("Status da coleta por loja", expanded=False):
        for linha_log in st.session_state.get("logs_lojas", []):
            st.write(linha_log)

    if not df_exibir.empty:
        if apenas_promocao:
            df_exibir = df_exibir[df_exibir["Em Promoção?"] == "Sim"]

        if filtro_exato:
            palavras = st.session_state["termo_buscado"].lower().split()
            df_exibir = df_exibir[
                df_exibir["Título"].str.lower().apply(lambda t: all(p in t for p in palavras))
            ]

    if df_exibir.empty:
        st.info("Nenhum livro corresponde aos filtros selecionados.")
    else:
        menor_linha = df_exibir.iloc[0]
        maior_desc = df_exibir["Desconto (%)"].max()
        preco_medio = df_exibir["Preço Atual (R$)"].mean()

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Ofertas Encontradas", len(df_exibir))
        m2.metric("Menor Preço", f"R$ {menor_linha['Preço Atual (R$)']:.2f}", menor_linha["Loja"])
        m3.metric("Maior Desconto", f"{maior_desc:.1f}%")
        m4.metric("Preço Médio", f"R$ {preco_medio:.2f}")

        st.divider()

        st.subheader("📊 Menor Preço Encontrado por Loja (R$)")
        menor_por_loja = df_exibir.groupby("Loja")["Preço Atual (R$)"].min()
        st.bar_chart(menor_por_loja)

        st.subheader("📋 Tabela Comparativa")
        st.dataframe(
            df_exibir,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Preço Atual (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "Preço Original (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "Desconto (%)": st.column_config.NumberColumn(format="%.1f%%"),
                "Link": st.column_config.LinkColumn("Link da Loja", display_text="Abrir oferta ↗"),
            },
        )

        buffer_excel = io.BytesIO()
        with pd.ExcelWriter(buffer_excel, engine="openpyxl") as writer:
            df_exibir.to_excel(writer, index=False, sheet_name="Preços")

        st.download_button(
            label="📥 Baixar Tabela em Excel (.xlsx)",
            data=buffer_excel.getvalue(),
            file_name=f"precos_{st.session_state['termo_buscado'].replace(' ', '_')}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
