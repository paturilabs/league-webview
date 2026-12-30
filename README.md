# League WebView

Um assistente para o cliente do League of Legends: junta essência, compra
campeões (inclusive só os seus favoritos), troca de nick, limpa a lista de amigos,
recusa pedidos de amizade, reinicia a interface sem deslogar e limpa logs e cache.

> Projeto independente, sem vínculo com a Riot Games. League of Legends e o ícone
> do jogo são marcas da Riot. O uso é por sua conta e risco.

## Como usar

1. Baixe o `LOLauto.exe` em [Releases](../../releases/latest).
2. Abra o League e faça login.
3. Execute o `LOLauto.exe`. Precisa do Edge ou do Chrome instalado.

Cada rotina tem um botão **?** explicando o que ela faz. Como o programa não tem
assinatura digital paga, o Windows pode mostrar um aviso na primeira execução.

Os favoritos ficam no `config.json`, ao lado do `.exe`.

## Prefere gerar o seu próprio .exe?

Você precisa do [Python 3.12](https://www.python.org/downloads/) (marque
*"Add python.exe to PATH"* na instalação).

1. Baixe o código: botão **Code → Download ZIP**, e extraia.
2. Abra um terminal na pasta e rode:

```bash
pip install -r requirements.txt nuitka
python build.py
```

3. O programa sai em `dist\LOLauto.exe`. A primeira vez demora alguns minutos.

Para só testar sem compilar: `python main.py`.

## "Tem infostealer?"

O código está todo aqui. O programa conversa apenas com o cliente do League no seu
próprio PC e não envia dados para fora. O `.exe` das Releases é compilado pelo
próprio GitHub a partir deste código, e dá para conferir com o
[GitHub CLI](https://cli.github.com/):

```bash
gh attestation verify LOLauto.exe -R paturilabs/league-webview
```
