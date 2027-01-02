; Which product is this installer for? Windows knows an installed copy by these names, so they are all the
; real app's or none is. On 1 Jan 2027 a test installer with an AppId of its own and the real name
; overwrote entries of the installed app. AppId and AppName are read back from [Setup]: what counts is
; what Setup will use. Included after [Setup], and again at the end for what is changed in between.
; Written as hashes, so that a tool which replaces the name or the AppId does not replace them here.
#define Plain(str S) Lowercase(Trim(StringChange(S, '"', '')))
#define RealName GetSHA256OfString(Plain(MyAppName)) == "7d311408adaf2092a9df399a34f2dd2f3496e7faac0839237901b96e7d92b32d"
#define RealTitle GetSHA256OfString(Plain(SetupSetting("AppName"))) == "7d311408adaf2092a9df399a34f2dd2f3496e7faac0839237901b96e7d92b32d"
#define RealSlug GetSHA256OfString(Plain(MyAppSlug)) == "7d311408adaf2092a9df399a34f2dd2f3496e7faac0839237901b96e7d92b32d"
#define RealExe GetSHA256OfString(Plain(MyAppExeName)) == "96e2b0e21c709eba968c9e547226edcc058dcb93af1c8c7fc6c603fea7fe37ed"
#define RealAppId GetSHA256OfString(Plain(SetupSetting("AppId"))) == "99a6c9d91cf445aeb9c32851862e247881c97a16cc5a0106b4eb767fdf92d4b9"
#define RealWindow GetSHA256OfString(Plain(MyTrayWindowClass)) == "9dc4b406d7567d12296d40a38b4ab315d67194f374fc5184d33d22586eb26c91"
#define RealPort GetSHA256OfString(Plain(MyDashboardPort)) == "33d9f4526b23543c77260989ff4439aca18cff76c61511b6987816f1e9fc6c32"
#define OfTheRealApp RealName + RealTitle + RealSlug + RealExe + RealAppId + RealWindow + RealPort
#if Plain(SetupSetting("AppId")) == ""
  #error There is no AppId: Setup would use the name instead
#elif OfTheRealApp == 7
  ; Only build_installer.ps1 passes this. A test tool that was meant to change the names, and did not,
  ; stops here instead of making an installer that replaces the installed app.
  #ifndef TheInstalledProduct
    #error This is the installer of the real app: build it with packaging\build_installer.ps1
  #endif
#elif OfTheRealApp != 0
  #error The names and the AppId do not belong together: change only PRODUCT_NAME, then generate identity.iss
#elif !defined(AsksForTheTestAccount)
  #error A test build has to ask for its Windows account: generate identity.iss, do not edit it
#endif
