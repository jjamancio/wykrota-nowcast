# wykrota-nowcast

Previsão automática das condições do céu para observação astronômica no **Observatório Wykrota** (Serra da Piedade, MG). O sistema combina duas fontes recebidas por rádio, com equipamento amador:

- a **radiossonda** lançada em Confins (SBCF), recebida com SDR pelo [radiosonde_auto_rx](https://github.com/projecthorus/radiosonde_auto_rx);
- as imagens e os produtos do satélite **GOES-19**, recebidos por HRIT e processados pelo [SatDump](https://github.com/SatDump/SatDump).

A cada execução sai um relatório em PDF com as notas de **transparência** e **seeing** (1 a 10), o **seeing estimado em segundos de arco** com o parâmetro de Fried r₀, o risco de **chuva** e de **orvalho** e uma recomendação: céu profundo, planetária/lunar ou não observar. Os relatórios podem ser publicados automaticamente numa GitHub Page.

![Página de relatórios (exemplo com dados simulados)](docs/pagina.png)

## Como funciona

```
 radiossonda (log do auto_rx) ──► astro_sounding.py ──► JSON com perfil, ventos e T/Td no observatório
                                                    │
 GOES-19 HRIT (SatDump):                             ▼
   canais 2, 7, 13, 15 ─────────► goes_nowcast.py ──► nuvens, cirrus, nevoeiro, tendência,
   L2: ACHA ACHT DSI LST TPW ─┘                       deslocamento e chegada das nuvens
                                                    │
                                                    ▼
                               astro_sounding.py --sat-json ──► relatório final (PDF + JSON)
                                                    │
                                                    ▼
                                   publicar.sh ──► GitHub Page (últimos 7 dias)
```

| Arquivo | Função |
|---|---|
| `astro_sounding.py` | Análise da sondagem: Skew-T, CAPE/CIN, camadas de nuvem, cisalhamento e número de Richardson, orvalho, notas e veredito. Combina com o satélite. |
| `perfil_modelo.py` | Reserva sem radiossonda recente: baixa o perfil vertical do modelo GFS/ECMWF (Open-Meteo) e grava no formato do log do auto_rx. |
| `goes_nowcast.py` | Nowcasting com o GOES-19: classificação de nuvens, raios de 25, 50 e 100 km, tendência, deslocamento e produtos L2. |
| `lrit_info.py` | Mostra o cabeçalho dos `.lrit` (produto, horário, tabela de calibração). |
| `previsao.sh` | Executa tudo em sequência. Ignora sondagens ainda em voo. |
| `gerar_site.py` / `publicar.sh` | Gera e publica a página com os PDFs. |
| `verificar.py` / `verificar.sh` | Confere as previsões com a nebulosidade observada pelo GOES-19 e com o registro manual. |
| `registro_observacoes.csv` | Registro do que os observadores viram (formato em [docs/registro_observacoes.md](docs/registro_observacoes.md)). |
| `astro_config.toml` | Todos os limiares das regras. |
| `config.local.sh.example` | Modelo da configuração da sua máquina (caminhos, observatório, publicação). |

## Instalação

```bash
git clone https://github.com/SEU_USUARIO/wykrota-nowcast.git
cd wykrota-nowcast
python3 -m venv ~/.venvs/astro
~/.venvs/astro/bin/pip install numpy pandas matplotlib reportlab pillow
cp config.local.sh.example config.local.sh   # ajuste caminhos e observatório
```

Requer Python 3.11 ou mais recente. O `product.cbor` do SatDump e os cabeçalhos LRIT são lidos por código próprio, sem dependências extras.

**Requisitos de recepção:**

- radiosonde_auto_rx gravando os `*_sonde.log`;
- SatDump (testado na 1.2.2) recebendo o GOES-19 HRIT, com "salvar LRIT" ativado para obter a calibração dos produtos L2.

## Uso

```bash
./previsao.sh                       # alvo: próxima 00Z
./previsao.sh 2026-11-25T00:00Z     # alvo explícito
```

Exemplo de cron, a cada 30 minutos. Com `--cron`, o script só trabalha entre o pôr do sol (menos
`CRON_ANTES_MIN`, padrão 30 min) e o início do crepúsculo matutino, e sai em silêncio fora disso. O horário
acompanha o pôr do sol ao longo do ano sem mexer no cron (em Wykrota, perto das 17h25 em junho e 18h20 no
fim de novembro):

```cron
*/30 16-23,0-6 * * * /caminho/wykrota-nowcast/previsao.sh --cron >> $HOME/astro_previsoes/cron.log 2>&1
```

Para ver os horários da noite: `python3 sol.py --lat -19.824167 --lon -43.690278`.

Limpeza diária dos dados antigos do SatDump e dos intermediários (dias configuráveis no `config.local.sh`;
`./limpeza.sh --teste` lista o que seria apagado sem apagar):

```cron
40 12 * * * /caminho/wykrota-nowcast/limpeza.sh >> $HOME/astro_previsoes/cron.log 2>&1
```

Também dá para rodar cada parte separadamente:

```bash
python3 astro_sounding.py LOG --site Wykrota --lat -19.824167 --lon -43.690278 --obs-elev 1500 --json s.json
python3 goes_nowcast.py --root ".../IMAGES/GOES-19/Full Disk" --l2-root ".../L2/GOES-19/Full Disk" \
    --lrit-dir ".../LRIT" --site Wykrota --lat -19.824167 --lon -43.690278 --sounding-json s.json --json g.json
python3 astro_sounding.py LOG --site Wykrota --lat -19.824167 --lon -43.690278 --obs-elev 1500 --sat-json g.json
```

- O vento sai em **km/h**. Para mudar, use `[unidades] vento` no `astro_config.toml` ou `--wind-unit m/s`.
- Use só a pasta `Full Disk`: os setores Mesoscale do HRIT cobrem a América do Norte.

## Sem radiossonda recente (reserva com modelo numérico)

Nem toda noite tem lançamento em Confins. O `previsao.sh` confere a idade da última sonda completa:

1. **Sonda com menos de `SONDA_IDADE_MAX_H` horas (padrão: 8):** usa a sonda, como sempre.
2. **Sonda mais velha e com internet:** o `perfil_modelo.py` baixa do [Open-Meteo](https://open-meteo.com) o perfil previsto para o horário-alvo (temperatura, umidade, vento e altura em cada nível de pressão), descarta os níveis abaixo do terreno e grava um log no mesmo formato do auto_rx. O relatório é feito com esse perfil e passa a se chamar "Modelo + Satélite GOES-19".
   - O **GFS** é tentado primeiro, por ter níveis a cada 25 hPa na baixa troposfera. O **ECMWF** aberto (0,25°) fica de reserva, com 13 níveis.
   - A ordem dos modelos fica em `MODELOS`, no `config.local.sh`.
3. **Sonda mais velha e sem internet:** segue com a última sonda (normalmente a das 12Z). O relatório abre com o aviso de que seeing, orvalho e instabilidade ficam pouco confiáveis.

Observações:

- O perfil de modelo tem **resolução vertical menor** que a de uma sonda. Camadas finas de turbulência ficam suavizadas, e o seeing calculado tende a sair otimista. Num teste com a sonda real reamostrada nos níveis do GFS, o seeing foi de 1,48″ para 1,32″.
- Dados de modelo: Open-Meteo.com (CC BY 4.0), API gratuita para uso não comercial.
- Para desligar a reserva, use `USAR_MODELO=0`.

## Consolidação das fontes (sonda + Open-Meteo + GOES-19)

O `consolidar.py` combina as três fontes hora a hora, ao longo da noite, com pesos que
dependem de Δt, a diferença entre o lançamento da radiossonda de Confins e a hora avaliada. A grade cobre a
noite astronômica (Sol abaixo de −18°, calculada pelo `sol.py`); com `janela = "fixa"` na seção
`[consolidacao]` volta a ser 20:00–06:00.

O seeing do Open-Meteo é calculado hora a hora pelo mesmo método físico da sonda (Cn² de Tatarskii, r₀ e
FWHM), aplicado ao perfil vertical do modelo de cada hora. Como o GFS tem níveis a cada 25 hPa, camadas finas
de cisalhamento ficam suavizadas e o valor tende a sair otimista; ajuste `fator_modelo_arcsec` comparando com
o FWHM registrado (`verificar.py`). Horas sem perfil usam a estimativa pelo vento em 250 hPa e CAPE.

| Seeing | Sonda (cisalhamento + Ri) | Open-Meteo (perfil do modelo, Cn² + CAPE) | GOES (topos frios, CAPE do DSI) |
|---|---|---|---|
| Δt ≤ 3 h | 45% | 35% | 20% |
| 3 h < Δt ≤ 6 h | 25% | 55% | 20% |
| Δt > 6 h | — | 80% (100% nas horas futuras) | 20% (só com imagem) |

Na tabela, "Open-Meteo" no seeing é o cálculo físico sobre o perfil do modelo (CAPE desconta pontos da nota).

| Transparência | GOES (banda 13 + teste de cirrus com a banda 9) | Sonda (UR, PW) | Open-Meteo (nuvens, visibilidade, UR) |
|---|---|---|---|
| Hora com imagem, Δt ≤ 6 h | 55% | 30% | 15% |
| Hora com imagem, Δt > 6 h | 70% | — | 30% |
| Hora atual sem imagem própria | última imagem: peso cheio até 1 h de idade, caindo a zero em 3 h | resto | resto |
| Horas futuras | persistência da última imagem: 60% (+1 h), 35% (+2 h), 15% (+3 h) | — | restante, corrigido pelo viés GOES − modelo |

Quando uma fonte falta (sem internet, sem imagem, sonda vencida), o peso dela é dividido proporcionalmente
entre as outras. O seeing em arcsec é a média ponderada das fontes que estimam arcsec (sonda e Open-Meteo); o
GOES só mexe na nota. As notas principais do relatório e da página são as da hora atual (ou do horário-alvo,
fora da noite). Os pesos ficam na seção `[consolidacao]` do `astro_config.toml`.

A série horária vem de `perfil_modelo.py --horario-json`, chamado pelo `previsao.sh` (`USAR_API=1`). Para
reprocessar uma noite passada: `astro_sounding.py ... --api-json serie.json --agora 2026-11-25T03:30Z`.

## Publicação na GitHub Page

Os relatórios ficam na branch `gh-pages`. Ela é **recriada a cada publicação com um único commit**, contendo só os PDFs dos últimos `DIAS_PAGINA` dias (padrão: 7), para que o repositório não cresça com PDFs antigos.

1. Gere uma chave SSH só para publicar:

   ```bash
   ssh-keygen -t ed25519 -N "" -f ~/.ssh/wykrota_deploy
   ```

2. No GitHub, abra **Settings → Deploy keys → Add deploy key**, cole o conteúdo de `~/.ssh/wykrota_deploy.pub` e marque **Allow write access**.
3. No `~/.ssh/config`, adicione:

   ```
   Host github-wykrota
       HostName github.com
       User git
       IdentityFile ~/.ssh/wykrota_deploy
       IdentitiesOnly yes
   ```

4. No `config.local.sh`, defina `PUBLICAR=1` e `GIT_REMOTE="git@github-wykrota:SEU_USUARIO/wykrota-nowcast.git"`.
5. Rode `./publicar.sh` uma vez. Depois, em **Settings → Pages**, escolha **Deploy from a branch → gh-pages → / (root)**.

A página fica em `https://SEU_USUARIO.github.io/wykrota-nowcast/`. O link fixo para o relatório mais recente é `…/relatorios/ultimo.pdf`. A página tem um modo de **luz vermelha**, para consultar no observatório sem perder a adaptação ao escuro.

## Validade do relatório

Cada relatório diz até quando pode ser usado (hora local), no quadro de resumo do PDF e na página:

| Parte | Vale até | Ajuste em `[validade]` |
|---|---|---|
| Nuvens e transparência, com satélite | último quadro do GOES + 3 h | `nuvens_satelite_h` |
| Nuvens e transparência, só com sondagem | lançamento da sonda + 12 h | `nuvens_sonda_h` |
| Seeing | lançamento da sonda + 18 h (no máximo até o amanhecer) | `seeing_h` |
| Orvalho | amanhecer (06:00) | `amanhecer_local` |

Quando a validade das nuvens passa, a página mostra um aviso para esperar a próxima atualização.

## Verificação das previsões

As notas só ficam confiáveis depois de comparadas com o que aconteceu. O `verificar.sh` faz isso todo dia:

1. **Automático, pelo satélite.** Para cada relatório, mede o céu claro e os cirrus num raio de 25 km do observatório, nas imagens do GOES-19 do horário-alvo até 3 h depois. Converte isso numa "transparência observada" de 1 a 10 e compara com a prevista. O resultado de cada imagem fica em cache, então a verificação continua valendo depois que as imagens forem apagadas.
2. **Registro dos observadores.** Se o `registro_observacoes.csv` tiver noites anotadas, compara também transparência e seeing com o que foi visto no local. O formato e as escalas estão em [docs/registro_observacoes.md](docs/registro_observacoes.md).

Cron sugerido, de manhã:

```cron
10 7 * * * /caminho/wykrota-nowcast/verificar.sh >> $HOME/astro_previsoes/cron.log 2>&1
```

Saídas em `$OUT/verificacao/`:

- `verificacao.csv`: uma linha por previsão;
- `verificacao_resumo.md`: viés (positivo = otimista demais), erro médio, acertos exatos e com ±1 ponto, por antecedência, mais a matriz de confusão.

A linha mais útil do resumo é a da nota final **com satélite pesando menos de 50%**. Quando o satélite pesa muito, a previsão já é praticamente uma observação.

Com algumas dezenas de noites verificadas, esses números indicam quais limiares do `astro_config.toml` ajustar.

## Como as notas são calculadas

**Sondagem**

- **Transparência (1 a 10):** parte de 10 e desconta pontos por camadas de nuvem prováveis ou possíveis (UR em relação à água acima de −20 °C, em relação ao gelo abaixo), por água precipitável alta e por umidade no primeiro quilômetro.
- **Seeing físico:** para cada camada de 200 m, do observatório (`--obs-elev`) até a tropopausa, o script calcula a constante de estrutura do índice de refração pela relação de Tatarskii:

  `Cn² = 2,8 · M² · L0^(4/3) · f(Ri)`, com `M = 79·10⁻⁶ · p / T² · dθ/dz`.

  - **Escala externa L0:** 10 m, valor típico da atmosfera livre.
  - **Peso f(Ri):** vale 1 nas camadas turbulentas (Ri < 0,25) e diminui nas estáveis, até um mínimo de 0,1.
  - **Integração:** com `J = ∫Cn² dz`, sai o parâmetro de Fried `r₀ = (0,423 · k² · J)^(−3/5)` e o seeing `ε = 0,98 · λ / r₀`, em 500 nm e no zênite.
- **Nota de seeing (1 a 10):** vem do valor em arcsec (≤ 0,7″ = 10, ≤ 0,85″ = 9, ≤ 1,0″ = 8 … ≥ 3,0″ = 1). Ela só perde pontos com instabilidade convectiva forte (CAPE, índice K) ou vento forte na altitude do observatório.
- **Limitação:** o seeing calculado é o da **atmosfera livre**. Não inclui a camada junto ao solo, a cúpula nem o telescópio, então o FWHM real tende a ser maior. O `verificar.py` compara os dois quando o registro manual tem FWHM.
- **Observatório:** as condições são lidas no perfil na altitude dele (`--obs-elev`). O relatório avisa se ele está dentro de uma camada úmida.

**Satélite**

- **Classificação dos pixels:**
  - opaca fria: canal 13 abaixo de 253 K;
  - nuvem: canal 13 bem abaixo da referência de céu claro;
  - cirrus fino: excesso de BT13 − BT15 sobre o céu claro local;
  - nevoeiro (só à noite): BT7 − BT13 ≤ −2 K.
- **Movimento:** correlação de fase entre quadros consecutivos, conferida com o vento da sondagem. O script amostra a região contra o vento para estimar a chegada ou abertura das nuvens.
- **Produtos L2:**
  - ACHA e ACHT: altura e temperatura dos topos;
  - DSI (CAPE) e TPW: substituem os valores da sonda quando o satélite está perto do horário-alvo;
  - LST: alerta de orvalho.
- **Nota final de transparência:** média ponderada entre satélite e sondagem. O peso do satélite cai de 100% (imagem no horário-alvo) a 0% (6 h de diferença).

| Skew-T gerado | Satélite com classificação (exemplo) |
|---|---|
| ![Skew-T](docs/skewt.png) | ![GOES-19](docs/quicklook_goes.png) |

## Limitações

- As notas vêm de **regras heurísticas** e são experimentais. Os limiares em `astro_config.toml` devem ser ajustados comparando com as noites reais.
- A sonda descreve o horário do voo. A das 12Z não capta a convecção da tarde; a das 00Z é a mais representativa para a noite.
- As PNGs do HRIT têm 8 bits (~1 K por nível no infravermelho). Cirrus muito tênues podem passar despercebidos, e nuvens presas à serra ficam no limite da resolução (~2,3 km em MG).
- Em céu totalmente encoberto e uniforme, a estimativa de deslocamento das nuvens fica pouco confiável.
- DSI, TPW e LST só existem em céu claro; ACHA e ACHT, só onde há nuvem.

## Créditos e dados

- Radiossonda: lançamentos operacionais em Confins, recebidos com [radiosonde_auto_rx](https://github.com/projecthorus/radiosonde_auto_rx).
- GOES-19: dados abertos da NOAA, recebidos por HRIT com o [SatDump](https://github.com/SatDump/SatDump).

## Licença

[GPL-3.0-or-later](LICENSE).
