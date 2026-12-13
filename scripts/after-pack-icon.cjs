#!/usr/bin/env node
/**
 * electron-builder afterPack 钩子：把应用图标和版本信息写进打包后的 .exe。
 *
 * 背景（为什么需要这个钩子）：
 *   之前为了让打包在「无签名证书 + 无管理员权限」的机器上跑通，package.json 里把
 *   win.signAndEditExecutable 设成了 false —— 这会同时跳过 electron-builder 的
 *   rcedit 步骤（写图标 + 版本资源）。结果是打包出来的 L4Director.exe 仍然是
 *   Electron 的原子图标，文件属性里写的还是 ProductName=Electron，即「打包版 ico 缺失」。
 *   直接把它改回 true 也不行：electron-builder 的 rcedit/signtool 会去 GitHub 下载
 *   winCodeSign 压缩包，网络不通、且解压里面的 macOS 符号链接需要管理员权限，打包直接失败。
 *
 * 为什么用 resedit：
 *   resedit 是纯 JS 的 PE 资源编辑器，electron-builder 自身就依赖它（用于写 asar
 *   完整性资源）。它不下载任何外部工具、不需要管理员，能直接改写 exe 的
 *   RT_GROUP_ICON / RT_ICON / VERSION 资源。所以在 afterPack 阶段（应用目录已生成、
 *   NSIS 安装包尚未组装）用它把图标和版本信息补上，既不触碰签名流程，也不会再掉图标。
 */
'use strict';

const fs = require('fs');
const path = require('path');

// resedit 是 app-builder-lib 的传递依赖；从 electron-builder 的安装路径解析，
// 避免要求本包直接声明它（同时也是 afterPack 被 electron-builder 加载时的运行环境）。
function loadResedit(projectDir) {
  const candidates = [
    'resedit',
    path.join(projectDir || '.', 'node_modules', 'resedit'),
    path.join(projectDir || '.', 'node_modules', 'app-builder-lib', 'node_modules', 'resedit'),
  ];
  let lastErr;
  for (const candidate of candidates) {
    try {
      return require(candidate);
    } catch (err) {
      lastErr = err;
    }
  }
  throw lastErr;
}

/**
 * @param {import('electron-builder').AfterPackContext} context
 */
module.exports = async function afterPackIcon(context) {
  if (context.electronPlatformName !== 'win32') {
    return;
  }

  const projectDir = context.packager.projectDir;
  const appInfo = context.packager.appInfo;
  const executableName = `${appInfo.productFilename}.exe`;
  const executablePath = path.join(context.appOutDir, executableName);
  const iconPath = path.join(projectDir, 'resources', 'icon.ico');

  if (!fs.existsSync(executablePath)) {
    console.warn(`[after-pack-icon] 找不到可执行文件，跳过：${executablePath}`);
    return;
  }
  if (!fs.existsSync(iconPath)) {
    console.warn(`[after-pack-icon] 找不到图标文件，跳过：${iconPath}`);
    return;
  }

  const ResEdit = loadResedit(projectDir);
  const { NtExecutable, NtExecutableResource, Resource, Data } = ResEdit;

  const originalBuffer = fs.readFileSync(executablePath);
  const executable = NtExecutable.from(originalBuffer, { ignoreCert: true });
  const resource = NtExecutableResource.from(executable);

  // ---- 1. 替换图标（RT_GROUP_ICON + RT_ICON）----
  // Electron 的 exe 里图标组固定是 id=1、lang=1033；replaceIconsForResource 会
  // 覆盖同 id/lang 的图标组，并清掉不再被引用的旧 RT_ICON 条目。
  const iconFile = Data.IconFile.from(fs.readFileSync(iconPath));
  const iconItems = iconFile.icons.map((item) => item.data);
  if (iconItems.length === 0) {
    throw new Error(`[after-pack-icon] 图标文件里没有可用图像：${iconPath}`);
  }
  const existingGroups = Resource.IconGroupEntry.fromEntries(resource.entries);
  const targetGroup = existingGroups[0];
  const groupId = targetGroup ? targetGroup.id : 1;
  const groupLang = targetGroup ? targetGroup.lang : 1033;
  Resource.IconGroupEntry.replaceIconsForResource(
    resource.entries,
    groupId,
    groupLang,
    iconItems,
  );

  // ---- 2. 写入版本信息（去掉 ProductName=Electron 这类残留）----
  const versionInfos = Resource.VersionInfo.fromEntries(resource.entries);
  if (versionInfos.length > 0) {
    const versionInfo = versionInfos[0];
    const languages = versionInfo.getAllLanguagesForStringValues();
    const language = languages[0] || { lang: 1033, codepage: 1200 };
    const version = appInfo.version || '0.0.0';

    const strings = {
      CompanyName: appInfo.companyName || 'EXbutter',
      FileDescription: appInfo.description || appInfo.productName,
      FileVersion: version,
      InternalName: appInfo.productFilename,
      LegalCopyright:
        appInfo.copyright || `Copyright © ${new Date().getFullYear()} ${appInfo.companyName || 'EXbutter'}`,
      OriginalFilename: executableName,
      ProductName: appInfo.productName,
      ProductVersion: version,
    };
    versionInfo.setStringValues(language, strings);
    versionInfo.setFileVersion(version, language.lang);
    versionInfo.setProductVersion(version, language.lang);
    versionInfo.outputToResourceEntries(resource.entries);
  } else {
    console.warn('[after-pack-icon] 未找到 VERSION 资源，只更新了图标');
  }

  resource.outputResource(executable);
  fs.writeFileSync(executablePath, Buffer.from(executable.generate()));

  const iconCount = iconItems.length;
  console.log(
    `[after-pack-icon] 已写入 ${iconCount} 个尺寸的应用图标与版本信息 → ${executableName}`,
  );
};
