# SiteCloner

SiteCloner é um aplicativo para Windows que baixa as páginas conectadas de um site para uma pasta no computador. Cole o link, escolha onde salvar e inicie o download. O projeto usa o motor do [HTTrack](https://github.com/xroche/httrack), com uma interface própria e recursos adicionais para revisar a cópia e lidar com alguns sites que dependem de JavaScript.

**Base atual: HTTrack 3.52.0.**

**[Baixar para Windows — Releases](https://github.com/Meg4HP/nlositecloner/releases)** · [Como usar](#como-usar) · [Compilar o código-fonte](#compilar-o-código-fonte)

O download pronto está em **Releases**. Baixe o ZIP da aplicação, extraia a pasta inteira e abra `SiteCloner.exe`. Não é necessário instalar Python, HTTrack, Playwright ou Chromium. O repositório contém o código-fonte; a aplicação compilada é distribuída separadamente.

## O que muda em relação ao HTTrack

- **Fluxo direto:** link e pasta de destino, sem projetos ou categorias. As configurações ficam recolhidas em **Opções avançadas**.
- **Interface própria:** fonte Geist, controles arredondados, seleção de pasta, progresso do download e exportação do resultado em ZIP.
- **Padrões ajustados:** user agent de Chrome no Android, com opção personalizada separada; preservação de links externos e filtro de rastreadores conhecidos ativados inicialmente.
- **Cookies em um único campo:** aceita JSON, header Cookie e Netscape. Importar um TXT ou JSON preenche esse mesmo campo para conferência e edição.
- **Relatório para revisão:** lista links absolutos e possíveis redirecionamentos, incluindo chamadas de funções que redirecionam, com o arquivo e a linha de cada ocorrência.
- **Captura opcional com navegador:** usa Playwright e Chromium sem janela quando identifica os padrões de bundles suportados. Executa JavaScript, explora rotas e interações, captura recursos estáticos e tenta corrigir recursos ausentes.
- **Visualização de cópias de frameworks:** servidor local gerenciado pelo aplicativo e atalho na pasta clonada para visualizar depois.
- **Finalização da cópia:** o cache do download tradicional só é removido após a conclusão e a geração do relatório. Downloads sem cookies interrompidos podem ser retomados.
- **Ajuste de charset:** mantém a codificação original e usa o comentário `fix de charset/codificacao` depois da abertura de `<html>`.

Preservar links externos mantém os endereços que apontam para outros domínios. O filtro de rastreadores impede o download de hosts conhecidos; ele não remove as referências do site nem impede requisições futuras a esses serviços. As duas opções têm funções diferentes.

## Como usar

### Requisitos

- Windows 10 ou Windows 11, de 64 bits (x64). A versão atual foi testada no Windows 11.
- Conexão com a internet para baixar os sites.
- Uma pasta de destino vazia, com permissão de gravação.
- Espaço livre suficiente para os arquivos do site.

### Baixar um site

1. [Baixe a aplicação em Releases](https://github.com/Meg4HP/nlositecloner/releases) e extraia o ZIP.
2. Abra `SiteCloner.exe` com dois cliques.
3. Cole o link do site.
4. Clique em **Escolher pasta** e selecione uma pasta vazia.
5. Clique em **Baixar site** e aguarde a conclusão.
6. Use **Abrir pasta** para acessar os arquivos ou **Exportar ZIP** para compactá-los.

As configurações adicionais ficam em **Opções avançadas**. O user agent padrão é uma opção fixa; para informar outro, selecione a opção personalizada.

### Cookies de sessão

Em **Opções avançadas**, cole os cookies no campo **Cookies de sessão**. O campo aceita JSON, header Cookie — como `nome=valor; outro=valor` — e Netscape. **Importar arquivo no campo** preenche esse mesmo campo com o conteúdo de um TXT ou JSON, que pode ser editado antes do download.

Ao usar cookies, escolha uma pasta vazia. Os dados de sessão não são incluídos nos arquivos do clone nem salvos nas preferências. Os arquivos de estado usados pelo motor são temporários; uma tentativa interrompida com cookies não pode ser retomada a partir desse estado. Os cookies não substituem outros requisitos de acesso exigidos pelo site.

### Tentar detectar frameworks

Essa opção fica em **Opções avançadas** e vem desmarcada. Assim, o programa usa o clonador tradicional.

Quando marcada, verifica a página inicial e usa a captura especializada somente se encontrar os dois padrões de bundles suportados. O navegador de apoio já está incluído na aplicação e trabalha sem abrir janela. Não é necessário instalar Playwright ou Chromium separadamente.

A rotina tenta preservar scripts, navegação e interações, verifica a cópia e pode corrigir recursos ausentes. O resultado fica em `SITECLONER-framework-validacao.txt`. Consulte esse arquivo para conhecer eventuais limitações. Se a rotina falhar, o programa tenta o clonador tradicional e registra o motivo em `SITECLONER-framework-fallback.txt`.

### Visualizar uma cópia de framework

Depois do download, clique em **Ver cópia**. O programa inicia o servidor local automaticamente e copia seu endereço. Abra esse endereço no navegador e mantenha o SiteCloner aberto enquanto estiver usando a cópia.

Para visualizar depois, o arquivo `visualizar-site.cmd` da pasta clonada inicia a visualização usando a instalação do SiteCloner que gerou a cópia. Se essa instalação for movida ou removida, o atalho precisará do SiteCloner disponível no caminho original. O programa não abre uma janela de navegador sozinho.

### Links, redirecionamentos e pixels

Ao concluir a clonagem, o programa gera `SITECLONER-links-e-redirecionamentos.txt` na pasta do site. O relatório indica os arquivos e as linhas com links absolutos e possíveis redirecionamentos, incluindo links e redirects para sites externos. Use-o para revisar e modificar esses endereços manualmente, se necessário. Ele também acompanha o ZIP exportado.

**Será necessário modificar/adicionar pixels (facebook, utmify, etc) manualmente.**

### APIs e serviços online

As APIs continuam acessando os serviços originais em tempo real. Respostas identificadas como API não são salvas para simulação ou uso local. Autenticação, permissões e regras de CORS dos serviços originais continuam necessárias. A cópia não reproduz serviços, contas nem bancos de dados.

### Usar em outro computador

Copie a pasta `SiteCloner` inteira, incluindo `_internal/` e `LEIA-ME.txt`. O executável precisa dos arquivos dessa subpasta para funcionar. Não há instalação nem configuração de Python para o usuário.

Windows de 32 bits não é compatível. O Python incluído [oferece suporte a partir do Windows 10](https://docs.python.org/3.14/using/windows.html#supported-windows-versions).

## Compilar o código-fonte

Se acabou de baixar o código do repositório, siga primeiro a preparação do ambiente na seção abaixo. O ambiente e os motores são preparados localmente e não acompanham o repositório.

Feche o SiteCloner e dê dois cliques em **[COMPILAR.cmd](COMPILAR.cmd)**. O script usa o Python de `.venv`, compila os fontes atuais e gera a pasta `SiteCloner/` fora do diretório de código-fonte. Não é necessário ativar o ambiente nem digitar comandos.

Mantenha `COMPILAR.cmd`, `build-portable.ps1`, `SiteCloner.spec`, os arquivos de requisitos, os fontes, recursos e dependências desta pasta. A pasta `build` é gerada automaticamente durante a compilação e não precisa ser publicada.

## Preparar outro computador para desenvolvimento

Instale Python de 64 bits com Tkinter. A compilação atual usa Python 3.14.4. Na pasta do código-fonte, execute:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe setup_engine.py
.\.venv\Scripts\python.exe setup_framework_browser.py
```

Depois, use **COMPILAR.cmd**. Se mover o ambiente local existente para outra pasta, `tools/repair_environment.py` ajusta os scripts e os caminhos dos executáveis de desenvolvimento sem reinstalar as bibliotecas.

## Organização do código-fonte

Os arquivos abaixo ficam na raiz do repositório.

- `sitecloner.py`: interface nativa com Geist, campos arredondados e Opções avançadas.
- `cloner.py`: configurações, clonagem tradicional, finalização, retomada sem cookies e exportação ZIP.
- `session_cookies.py`: entrada única em JSON, header Cookie ou Netscape e adaptação para os mecanismos de clonagem.
- `framework_detector.py`: detecção opcional dos bundles da página inicial.
- `framework_cloner.py`: captura com Playwright/Chromium headless, exploração, validação e reparos limitados.
- `framework_assets.py` e `assets/framework-runtime.js`: recursos compartilhados, referências locais, imports e chamadas aos serviços originais.
- `framework_server.py`: visualização HTTP local gerenciada.
- `charset_fix.py`: anotação de charset depois de `<html>`, sem recodificar o documento.
- `site_audit.py`: relatório de links absolutos, links externos e possíveis redirects, com arquivo e linha.
- `ui_fonts.py`, `ui_fields.py` e `assets/`: fontes, placeholders e recursos visuais.
- `httrack/`: fontes originais do motor, incluindo coucal e os arquivos que sua compilação exige.
- `bin/httrack/`: motor portátil oficial HTTrack 3.52.0 e suas bibliotecas.
- `bin/playwright/`: Chromium headless usado na captura moderna.
- `tools/generate_icon.py`: geração do ícone a partir do recurso vetorial.

## Comportamento

O fluxo padrão usa o HTTrack. Preservar links externos e Ignorar rastreadores conhecidos vêm marcados. O user agent padrão é Chrome no Android, com uma opção separada para personalização. O filtro de rastreadores bloqueia downloads dos hosts conhecidos; não remove referências nem impede acesso posterior aos serviços online.

**Tentar detectar frameworks** vem desmarcado. Desmarcado, não executa detector nem navegador. Marcado, um parser exige conjuntamente `/assets/index-ID.js` e `/assets/index-ID.css`, com IDs ASCII alfanuméricos de pelo menos cinco caracteres, que podem ser diferentes. Sem os dois padrões, mantém o mecanismo tradicional.

Quando detectado, Playwright/Chromium funciona sem janela. A rotina executa JavaScript, explora interações seguras e rotas SPA, captura recursos estáticos, adapta referências e imports e valida a cópia no servidor local. Imagens em bundles, lazy loading e variantes de srcset também são procuradas. Os originais dos scripts transformados e fontes recuperáveis de source maps são preservados. Se a rotina falhar, tenta o clonador tradicional e registra o motivo.

Os recursos são compartilhados, e cada página moderna tem sua pasta e index.html. Não são criados manifestos separados. As APIs continuam nos serviços originais; respostas identificadas como API não são salvas, simuladas ou usadas como dados estáticos. DOM e screenshots de comparação são analisados somente em memória. O servidor local não faz proxy nem contorna CORS, autenticação ou certificados.

O campo opcional de cookies aceita JSON, header Cookie e Netscape. Importar arquivo apenas preenche esse mesmo campo editável. Cookies sem domínio são associados ao host do link. Os dados não entram nas preferências nem nos arquivos do clone. No fluxo tradicional autenticado, o arquivo de cookies e o estado do motor são temporários, fora da pasta clonada. Downloads com cookies exigem pasta vazia e não mantêm autenticação para retomada. Sem cookies, o cache é preservado em interrupções e removido somente após conclusão e relatório.

O relatório `SITECLONER-links-e-redirecionamentos.txt` informa arquivo e linha dos links e redirects para revisão manual. Ele acompanha a exportação ZIP. Será necessário modificar/adicionar pixels (facebook, utmify, etc) manualmente.

## Limites

`CaptureLimits` centraliza 80 páginas, profundidade 8, 12 ações por página, 120 ações totais, 2.500 recursos, 32 MiB por recurso, 256 MiB total e 300 segundos, com até duas tentativas adicionais de reparo. A exploração não envia formulários nem executa compras, exclusões ou alterações de conta automaticamente.

A validação cobre páginas e interações observadas. Não existe reconstrução universal de aplicações nem dos serviços do servidor. Autenticação, CAPTCHA, DRM, CORS, loaders não convencionais e endpoints arbitrários que imitem arquivos estáticos podem exigir revisão.

## Distribuição

A versão cliente contém `SiteCloner.exe`, `_internal/` e `LEIA-ME.txt`. Compartilhe a pasta inteira. O usuário não precisa instalar Python, HTTrack ou Chromium.

HTTrack mantém sua licença GPL-3.0-or-later, em [`httrack/COPYING`](httrack/COPYING), incluída no pacote. Os componentes de terceiros preservam suas licenças. As fontes Geist têm licença SIL OFL 1.1 em [`assets/fonts/OFL.txt`](assets/fonts/OFL.txt).

Para a publicação do código, não inclua `.venv`, `build`, binários gerados, a distribuição cliente nem arquivos locais de instruções. O aplicativo compilado é distribuído separadamente em Releases.
