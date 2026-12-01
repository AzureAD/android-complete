
# Introduction

This repository contains a build gradle and git alias commands for building ADAL, MSAL, Authentication Broker, Common and test apps.  This project is intended for use by developers building and verifying integration primarily between ADAL, MSAL and the Android Authentication Broker.

## Development and verification

Start with [AGENTS.md](AGENTS.md) for repository boundaries, setup, and build/test
commands. After provisioning the independent checkouts, SDK, and feed access,
run `pwsh -File .\scripts\verify.ps1` on Windows for core local-debug builds,
unit tests, and lint. Device/UI and optional-project checks are separate.

## AI-Driven Feature Development

Software Factory supports AI-driven feature development through native Copilot
Dynamic Workflows from Copilot app chat, Copilot CLI chat, or an optional local UI.

**Quick Start (dashboard + chat)**: Follow the
[5-minute Quick Start](AI%20Driven%20Development%20Guide.md#quick-start-5-minutes),
or run the one-time setup from the repository root:
```powershell
.\tools\software-factory\install.ps1
# Open a new PowerShell window (or run `. $PROFILE`), then launch from anywhere:
sf-dashboard
```

`install.ps1` automatically checks/installs Node.js 24+ (via `winget`), installs
Software Factory + Web Studio, and registers `sf-dashboard` and `sf-doctor` in
your PowerShell `$PROFILE`. For opt-out flags (`-NoWebUI`, `-NoProfile`,
`-NoNodeInstall`), direct launch without modifying `$PROFILE`
(`.\tools\software-factory\sf-dashboard.ps1`), and full documentation, see
[Software Factory](tools/software-factory/README.md).

The shared core covers requirements, guarded design, reviewed planning, separate
backlog/dispatch approvals, provider operations, monitoring, and native recovery.
See the [implementation plan](docs/software-factory-implementation-plan.md).
See the [migration guide](AI%20Driven%20Development%20Guide.md) for retired
Feature Orchestrator entry points. The Software Factory guide includes the new
VS Code MCP adapter setup and its host-acceptance limits; the retired extension
is not a fallback.

For guided human input in the GitHub Copilot app, use the shared
[Requirements Builder canvas](.github/extensions/RequirementsBuilder/README.md).
It provides examples, reviewable AI suggestions, private saved drafts and
Markdown export using the existing version-3 requirements template. It does
not create work items or start workflows automatically.

### Shared MCP configuration

The repository declares the same ten integrations for each supported client:
`mcp-ado-identitydivision`, `azure-mcp-server`, `workiq`, `s360-breeze-mcp`,
`android-dri-search`, `es-chat`, `m365-user`, `kusto`, `bluebird`, and `icm`.

| Client | Repository configuration |
| --- | --- |
| GitHub Copilot app / CLI | [`.github/mcp.json`](.github/mcp.json), using `mcpServers` |
| VS Code | [`.vscode/mcp.json`](.vscode/mcp.json), using `servers` |
| Agency | [`agency.toml`](agency.toml), using native built-ins and custom servers |

Keep these declarations in sync when adding, removing, or changing an integration.
Agency retains its native ADO, WorkIQ, S360, Kusto, IcM, ES Chat, M365 User, and
Bluebird integrations. JSON clients use `agency mcp <name>` stdio adapters for
Kusto, IcM, ES Chat, M365 User, and Bluebird.
These adapters require the [Agency CLI](https://aka.ms/agency) on `PATH`. They are
not standalone, Agency-free servers. Azure MCP also includes Kusto tools, but is
not a replacement for the native Kusto tool surface used by the investigation skills.
Node.js / `npx` is required for the ADO, Azure MCP, and WorkIQ JSON declarations.
Bluebird explicitly targets `IdentityDivision` / `Engineering` across all
configurations because this workspace's GitHub remote cannot supply its ADO
scope. No repository or branch is pinned, so the project-wide indexed
repositories and server-selected branches remain available.

Trust the checkout/configuration in the client and complete per-user sign-in and
service permissions. Shared JSON ADO uses Azure CLI authentication (`az login`
with an authorized account); VS Code retains its organization prompt and existing
ADO authentication behavior. Agency manages authentication for its built-ins.
No tokens, credentials, or authorization headers belong in these files.

The [Copilot CLI discovery documentation](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers#adding-per-repository-mcp-servers)
lists `.github/mcp.json` and checkout-local `.mcp.json`; it does not read
`.vscode/mcp.json`. No redundant root `.mcp.json` is checked in here: a local file
can take precedence over the shared file. The legacy Feature Orchestrator plugin
and its bundled `.mcp.json` are retired (see
[`feature-orchestrator-plugin/README.md`](feature-orchestrator-plugin/README.md)).
Personal/global settings are intentionally not changed. The app's
`.github/github-app.yml` configures instructions/scripts/automation, not MCP
server definitions. Unrelated user-installed MCPs are not added without an
approved server definition.

Configuration parity does not guarantee startup or connectivity: missing Agency,
Node.js, Azure CLI, client trust, sign-in, or service access remains a per-user
setup requirement. Validate Agency's repository file without contacting services:

```powershell
agency config check --skip-remotes .\agency.toml
```

## Pre-requisites

The android related auth projects pull artifacts from public and private package repositories.  The private artifacts are published using Azure DevOps.  You will need to generate
and store the credentials for the Identity and Aria azure devops instances.

- [Android DevX Dependency Feed](https://identitydivision.visualstudio.com/DevEx/_packaging?_a=feed&feed=AndroidADAL)
For this, you'll need a Personal Access Token (PAT) under IdentityDivision organization.
1. Go to https://identitydivision.visualstudio.com/_usersSettings/tokens
2. Select "New Token"
3. Select Organization -> IdentityDivision
4. Set the token expiration date as you see fit
5. Select Scopes -> Packaging Read

**Copy this token and save it.  It is your vstsMavenAccessToken, placed in gradle.properties below.**  It is used by your local gradle builds to access artifacts in the microsoft maven repository in visualstudio online.  If you see errors like "Could not HEAD 'https://identitydivision.pkgs.visualstudio.com/_packaging/AndroidADAL/maven/v1/com/microsoft/device/display/display-mask/0.3.0/display-mask-0.3.0.pom'. Received status code 401 from server: Unauthorized" then this token is not set up correctly.

- [Private GitHub Repositories](https://repos.opensource.microsoft.com/)
1. Go to https://repos.opensource.microsoft.com/. You'll need a github account.
2. Join 'AzureAD' organization (to get an access to Broker) via https://repos.opensource.microsoft.com/AzureAD/join
3. Join 'Microsoft' organization (to get an access to Authenticator app's submodule.) via https://repos.opensource.microsoft.com/Microsoft/join
4. Set up your github credential on your dev machine. 
    - You can [connect to github with ssh](https://help.github.com/en/github/authenticating-to-github/connecting-to-github-with-ssh). (recommended for OSX)
    - Alternatively, you can create a [Personal Access Token](https://help.github.com/en/github/authenticating-to-github/creating-a-personal-access-token-for-the-command-line) and use it as a password when prompted in command line.

Then add the following to your gradle properties (in your user folder on windows in the .gradle folder.  You may need to create this file: gradle.properties. Learn more about gradle configuration properties [here](https://docs.gradle.org/current/userguide/build_environment.html#sec:gradle_configuration_properties)) file using the token values from the generate credentials UI:

```gradle.properties
vstsUsername=VSTS 
vstsMavenAccessToken=[Insert a PAT for the Android DevX Feed here]
adoMsazureAuthAppAccessToken=[Insert a PAT for the Authenticator App Feed here] (Only needed if you set up Authenticator App Dependency Feed)
vstsOfficeMavenAccessToken=[Insert a PAT for Office Feed here]
```

>NOTE: By default, this global gradle.properties is located at
>1. ~/.gradle/gradle.properties (OSX)
>2. C:\Users\\<USER_NAME>\\.gradle\gradle.properties (Windows)
>
> (The folders could be hidden)

>NOTE: The sample configuration produced by Azure DevOps changed when the service was renamed from Visual Studio Online to Azure DevOps... the vstsUsername VSTS is still accepted.

## Install

1. Clone the repo
2. Run the following commands from within the repo to register the custom aliases and initiate the clone and setup for the Android projects/repositories

```bash
# Include the .gitconfig file included with project to your local gitconfig
git config --local include.path ../.gitconfig
# Run this newly minted command to clone each repo as a subfolder
git droidSetup
```

3. Open Android Studio and open project from the folder you cloned into (project: android_auth)
4. Update your build variants to point to use localDebug.  See more in the next section.
5. (OSX only) Install [Powershell](https://docs.microsoft.com/en-us/powershell/scripting/install/installing-powershell-core-on-macos?view=powershell-7.1)
6. Install [Lombok Plugin](https://plugins.jetbrains.com/plugin/6317-lombok) in Android Studio, see next section.

## Installing Lombok to Android Studio

Lombok plugin is usually loaded automatically. If not, install it by following the official guide: : https://projectlombok.org/setup/android

## Build Variants

All projects with the exception of "Common" and "MSAuthenticator" have local, dist and snapshot variants.  Where:

- local: Indicates that local dependencies and build configuration should be used.  
- snapshot: Indicates that nightly build artifacts and build configuration should be used.
- dist: Indicates that release dependencies and build configuration should be used.

The default build variants, cannot be configured via gradle, to the best of my knowledge.  As a result you'll need to configure them.  Generally you will want to set everything to:

localDebug

Where "local" is the name of the variant and "Debug" is the build type.

For MSAuthenticator, please use "devDebug" to test against PROD, and "integrationDebug" to test against INT.

## Authenticator App (Opt-in)

Authenticator modules are **excluded by default** so Gradle sync/build stays fast for developers who don't work on Authenticator. To enable them, edit the **root `gradle.properties`** — not the one in `authenticator/` but the one at the root of the repo. Turn these two lines ON:

```properties
includeAuthenticatorApp=true
android.enableJetifier=true
```

Then re-sync Gradle in Android Studio. That's it — one file, two lines.

#### If `authenticator/` isn't on disk yet

Flipping the flag to `true` in a checkout where `droidSetup` was previously run with Authenticator disabled will cause Gradle sync to fail fast with a clear message. The fix is:

```bash
git droidSetup    # idempotent — clones only what's missing
```

If `authenticator/` exists but looks partial (e.g. `authenticator/PhoneFactor/` is missing), remove it first:

```bash
rm -rf authenticator && git droidSetup
```

#### To opt back out

Flip both flags back to `false` in `gradle.properties` and re-sync. The `authenticator/` checkout can stay on disk — Gradle simply won't include it.
## Projects Properties (Command Line Build flags)

We support a number of different project properties as command line flags across some of our modules. Please read the doc on [Gradle Project Properties](./docs/ProjectBuild/gradle_project_properties.md) to learn more about them.

## Usage - Custom git commands

Running droidSetup will clone ADAL, MSAL, Broker (AD Accounts) and Common into sub-folders.  Each of these folders is a separate git repo.
In order to help ease the management of changes to those repos the following custom git commands are provided for your convenience.  Please feel free to propose
additional commands and/or changes to this initial set.

A typical flow would include:

```bash
# Create a new feature branch in each repo
git droidNewFeature githubid-newfeature

# Make the changes for your feature/change

# Check status
git droidStatus

# If changes to common were made
# Push changes to common then run droidUpdateCommon
git droidUpdateCommon

# Push changes made to other repos

# On Github create PRs to integrate the feature branches

```
> NOTE: Open to adding support for droidPush and for opening PRs from the command line.

### droidUpdateCommon

This build places a shared common repo at the root of the global project.  In order to ensure that your checkin builds for ADAL, MSAL and broker are updated with the correct sub-module pointer the following command is provided to update the sub-modules to the matching revision.

```bat
git droidUpdateCommon
```

>NOTE: Your changes to common need to be committed and pushed to github in order for the sub-module update to succeed.

### droidStatus

Outputs the git status for each of the repos under the project

```bat
git droidStatus
```

### droidNewFeature

Creates a new feature with the specified name in each of the repositories

```bat
git droidNewFeature <nameofnewfeaturebranch>
```

### droidCheckout

Attempts to check out the specified branch in each repo

```bat
git droidCheckout <nameofbranchtocheckout>
```

### droidPull

Pulls changes from origin to local for each repository

```bat
git droidPull
```

### droidStash

Runs stash on each of the repositories...

```bat
git droidStash
git droidStash apply
git droidStash clear
```

# Contributing

This project welcomes contributions and suggestions.  Most contributions require you to agree to a
Contributor License Agreement (CLA) declaring that you have the right to, and actually do, grant us
the rights to use your contribution. For details, visit https://cla.microsoft.com.

When you submit a pull request, a CLA-bot will automatically determine whether you need to provide
a CLA and decorate the PR appropriately (e.g., label, comment). Simply follow the instructions
provided by the bot. You will only need to do this once across all repos using our CLA.

This project has adopted the [Microsoft Open Source Code of Conduct](https://opensource.microsoft.com/codeofconduct/).
For more information see the [Code of Conduct FAQ](https://opensource.microsoft.com/codeofconduct/faq/) or
contact [opencode@microsoft.com](mailto:opencode@microsoft.com) with any additional questions or comments.
