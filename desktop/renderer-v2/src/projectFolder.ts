// 把原生文件夹选择交给项目入口，并将选中的目录绑定为项目资源。
// 由聊天页发起项目选择，文件夹路径来自桌面原生选择器。
import {api} from './client';
import type {Project} from './generated';

export async function chooseFolderProject():Promise<Project|null>{
  const path=await window.workbench.chooseProject('project');
  return path?api<Project>('/api/v2/projects',{path,confirm:true}):null;
}
