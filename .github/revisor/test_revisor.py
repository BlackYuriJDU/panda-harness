# Arquivo igual em todos os projetos: fica fora do lint e do formatador de cada um.
# ruff: noqa
# fmt: off
"""python3 .github/revisor/test_revisor.py"""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import revisor as r  # noqa: E402

PATCH = "@@ -1,3 +1,4 @@\n a = 1\n-b = 2\n+b = 3\n+c = a / b\n d = 4\n\\ No newline at end of file"


class Testes(unittest.TestCase):
    def test_linhas_do_diff(self):
        self.assertEqual(r.validas(PATCH), {1: "a = 1", 2: "b = 3", 3: "c = a / b", 4: "d = 4"})

    def test_segundo_bloco_reinicia_a_contagem(self):
        self.assertIn(40, r.validas(PATCH + "\n@@ -30,1 +40,1 @@\n+x"))

    def test_ancora_pelo_trecho_e_recusa_linha_fora(self):
        v = r.validas(PATCH)
        self.assertEqual(r.ancorar(99, "c = a / b", v), 3)
        self.assertEqual(r.ancorar(2, "", v), 2)
        self.assertIsNone(r.ancorar(99, "nao existe", v))

    def test_so_modelo_do_go_sem_retencao(self):
        self.assertEqual(r.modelo("glm-5.3#high"), "opencode-go/glm-5.3#high")
        self.assertEqual(r.modelo("opencode-go/kimi-k3"), "opencode-go/kimi-k3")
        for ruim in ("opencode/glm-5.3", "openai/gpt", "gpt-6-luna", "claude-haiku-5-5",
                     "grok-4.7", "beam-contributor", "iceman-contributor-free"):
            with self.assertRaises(SystemExit, msg=ruim):
                r.modelo(ruim)

    def test_nao_segue_link_simbolico(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as fora:
            segredo = os.path.join(fora, "segredo")
            with open(segredo, "w") as f:
                f.write("CHAVE")
            os.symlink(segredo, os.path.join(d, "a.py"))
            os.symlink(fora, os.path.join(d, "pasta"))
            with open(os.path.join(d, "ok.py"), "w") as f:
                f.write("x = 1")
            self.assertIsNone(r.ler_seguro(d, "a.py", 1000))
            self.assertIsNone(r.ler_seguro(d, "pasta/segredo", 1000))
            self.assertIsNone(r.ler_seguro(d, "../" + os.path.basename(fora) + "/segredo", 1000))
            self.assertEqual(r.ler_seguro(d, "ok.py", 1000), "x = 1")

    def test_json_no_meio_de_texto(self):
        texto = 'Segue:\n```json\n{"achados": [{"a": "{"}], "resumo": "x"}\n```\nfim'
        self.assertEqual(r.extrair(texto, "achados")["resumo"], "x")
        self.assertIsNone(r.extrair("nada aqui {", "achados"))

    def test_saida_nao_marca_nem_linka(self):
        s = r.limpar('@fulano veja ![x](http://m.al/p?k=1) [aqui](http://m.al) www.m.al <img src=x> '
                     '<!-- revisor:fp=000000000000 --> `a < b`')
        self.assertNotIn("@fulano", s)
        self.assertNotIn("![", s)
        self.assertNotIn("](", s)
        self.assertNotIn("<img", s)
        self.assertNotIn("<!--", s)
        self.assertIn("`www.m.al`", s)
        self.assertIn("`a < b`", s)

    def test_cerca_maior_que_o_conteudo(self):
        self.assertTrue(r.cercar("```\nx\n```").startswith("````\n"))

    def test_dados_vao_so_pelo_nome_e_codigo_primeiro(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            arquivos = [{"filename": "a.md", "status": "added", "patch": PATCH},
                        {"filename": "dados.tsv", "status": "added", "patch": PATCH},
                        {"filename": "z.py", "status": "added", "patch": PATCH}]
            lotes, sobra, nomes, corte = r.montar_lotes(d, arquivos)
            self.assertEqual([n for n, _ in lotes[0]], ["z.py", "a.md"])
            self.assertEqual((sobra, nomes, corte), ([], ["dados.tsv (added)"], 0))
            self.assertEqual(r.montar_lotes(d, arquivos[1:2])[0], [[]])

    def test_mostra_a_definicao_da_funcao_chamada(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            with open(os.path.join(d, "lib.py"), "w") as f:
                f.write("def log_abf(beta, se, w):\n    # w e variancia\n    return beta\n")
            subprocess.run(["git", "-C", d, "add", "-A"], check=True)
            patch = "@@ -1,1 +1,2 @@\n a = 1\n+x = log_abf(b, s, 0.2)"
            texto = r.definicoes(d, {"filename": "uso.py", "patch": patch})
            self.assertIn("lib.py:1", texto)
            self.assertIn("w e variancia", texto)
            self.assertEqual(r.definicoes(d, {"filename": "lib.py", "patch": patch}), "")

    def test_pr_grande_perde_contexto_antes_de_perder_arquivo(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            arquivos = []
            for n in range(20):
                with open(os.path.join(d, f"m{n}.py"), "w") as f:
                    f.write("x = 1\n" * 11_000)
                arquivos.append({"filename": f"m{n}.py", "status": "modified", "patch": PATCH})
            lotes, sobra, _, corte = r.montar_lotes(d, arquivos)
            self.assertEqual((len(lotes), sobra, corte), (1, [], 1))

    def achado(self, titulo, linha, trecho, gravidade="media"):
        return {"arquivo": "a.py", "linha": linha, "trecho": trecho, "titulo": titulo,
                "cenario": "x", "gravidade": gravidade}

    def test_uniao_junta_so_a_mesma_linha_e_guarda_os_dois_textos(self):
        patches = {"a.py": PATCH}
        um = self.achado("divide", 3, "c = a / b")
        mesma = self.achado("outro defeito", 3, "", "alta")
        vizinha = self.achado("zero", 2, "b = 3")
        juntos = r.juntar([("m1", {"achados": [um]}), ("m2", {"achados": [mesma, vizinha]})], patches)
        self.assertEqual([(a["titulo"], a["dois"], a["gravidade"], a["tambem"]) for a in juntos],
                         [("divide", True, "alta", ["outro defeito: x"]), ("zero", False, "media", [])])

    def lote(self, vereditos, segundo_responde=True):
        """Um achado do primeiro modelo, conferido com a resposta dada."""
        def tentar(modelo, _pedido, _anexos, chave):
            if chave == "vereditos":
                return vereditos
            if modelo == "m1":
                return {"achados": [self.achado("divide", 3, "c = a / b")]}
            return {"achados": []} if segundo_responde else None

        with mock.patch.object(r, "tentar", tentar):
            _, mantidos, descartados, completo, _, _ = r.revisar_lote(
                ["m1", "m2"], None, {}, {"a.py": PATCH}, "nada")
        return [bool(a.get("sem_conferencia")) for a in mantidos], descartados, completo

    def test_achado_so_some_com_descarte_explicito(self):
        sim = {"vereditos": [{"id": 1, "veredito": "confirmado"}]}
        nao = {"vereditos": [{"id": 1, "veredito": "descartado"}]}
        self.assertEqual(self.lote(sim), ([False], 0, True))
        self.assertEqual(self.lote(nao), ([], 1, True))
        for incompleto in ({"vereditos": []}, {"vereditos": [{"id": 1, "veredito": "talvez"}]}, None):
            self.assertEqual(self.lote(incompleto), ([True], 0, False), incompleto)

    def test_o_mesmo_defeito_em_linhas_diferentes_vira_um_so(self):
        for respostas in ({"m1": [2, 1], "m2": [1, 2]}, {"m1": [2, 1], "m2": None}):
            def tentar(modelo, _pedido, _anexos, chave):
                if chave == "vereditos":
                    par = respostas[modelo]
                    return {"vereditos": [{"id": par[0], "veredito": "repetido", "igual_a": par[1]}] if par else
                            [{"id": 1, "veredito": "descartado"}]}
                achado = ("divide", 3, "c = a / b") if modelo == "m1" else ("zero", 2, "b = 3", "alta")
                return {"achados": [self.achado(*achado)]}

            with mock.patch.object(r, "tentar", tentar):
                _, mantidos, _, completo, _, _ = r.revisar_lote(
                    ["m1", "m2"], None, {}, {"a.py": PATCH}, "nada")
            self.assertEqual([(a["titulo"], a["dois"], a["gravidade"], a["tambem"]) for a in mantidos],
                             [("divide", True, "alta", ["zero: x"])])
            self.assertTrue(completo)

    def test_repetido_sem_par_valido_nao_some(self):
        for par in (9, 1, None, [], {}, True, "x", 1.5):
            falso = {"vereditos": [{"id": 1, "veredito": "repetido", "igual_a": par}]}
            self.assertEqual(self.lote(falso), ([True], 0, False), par)

    def test_modelo_que_confere_a_si_mesmo_nao_conta_como_conferencia(self):
        sim = {"vereditos": [{"id": 1, "veredito": "confirmado"}]}
        self.assertEqual(self.lote(sim, segundo_responde=False), ([True], 0, False))

    def test_cota_vem_dentro_de_usage_e_sem_leitura_para(self):
        def uso(**p):
            return {"usage": {j: {"status": "ok", "percent": p.get(j, 0)}
                              for j in ("rolling", "weekly", "monthly")}}
        self.assertIsNone(r.ler_cota(uso(rolling=30, weekly=79, monthly=89), 80))
        self.assertIn("rolling", r.ler_cota(uso(rolling=80), 80))
        self.assertIn("weekly", r.ler_cota(uso(weekly=95), 80))
        self.assertIn("monthly", r.ler_cota(uso(monthly=90), 80))
        for estranho in ({}, [], uso(rolling=1)["usage"], {"usage": {"rolling": None}}):
            self.assertIn("nao consegui", r.ler_cota(estranho, 80), estranho)

    def test_nome_de_arquivo_nao_escapa_do_codigo(self):
        s = r.local({"arquivo": "n\n\n@alguem`x\n\nf.md", "linha": 2})
        self.assertEqual(s, "`n @alguem'x f.md:2`")

    def test_imagem_por_referencia_e_crase_quebrada(self):
        s = r.limpar("![p][t]\n\n[t]: //mal.invalid/i.png")
        self.assertNotIn("[", s)
        for truque in ("`a\n` @alguem `b`", "``a @alguem"):
            self.assertNotIn("@alguem", r.limpar(truque), truque)
        # crase escapada vira crase de verdade: o texto fica mesmo dentro de codigo
        self.assertEqual(r.limpar("\\` @alguem `"), "` @alguem `")

    def test_corpo_grande_e_dividido_sem_perder_achado(self):
        textos = [f"<{n}>" + "x" * 5000 for n in range(24)]
        grupos = r.em_grupos(textos)
        self.assertTrue(all(len(g) <= 55_000 for g in grupos))
        self.assertEqual("".join(grupos), "".join(textos))

    def test_pulo_por_cota_nao_avanca_o_commit(self):
        base = {"sha": "b" * 40, "anterior": "a" * 40, "parou": "cota", "achados": []}
        self.assertIn("sha=" + "a" * 40, r.texto_resumo(base, []))


if __name__ == "__main__":
    unittest.main()
