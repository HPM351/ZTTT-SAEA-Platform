import assert from 'node:assert/strict';
import test from 'node:test';
import { childPath, customLocations, samePath, setupLocation, storageRoot } from '../src/utils/workspacePaths.js';

test('单一数据目录支持盘符、父目录和已有 HPM_Data 目录', () => {
  assert.equal(storageRoot('D:\\'), 'D:\\HPM_Data');
  assert.equal(storageRoot('D:/仿真 数据/'), 'D:\\仿真 数据\\HPM_Data');
  assert.equal(storageRoot(' "D:\\仿真 数据\\HPM_Data\\" '), 'D:\\仿真 数据\\HPM_Data');
  assert.equal(storageRoot('D:\\hpm_data'), 'D:\\hpm_data');
  assert.equal(storageRoot('/tmp/hello/'), '/tmp/hello/HPM_Data');
  assert.equal(storageRoot(''), '');
  assert.ok(samePath('d:/hpm_data/', 'D:\\HPM_Data'));
  assert.equal(childPath('D:\\HPM_Data', 'magic_runs'), 'D:\\HPM_Data\\magic_runs');
});

test('只改求解器时保留旧目录，复用旧库或新建工作区时分别提交', () => {
  const initial = {mode:'new',root:'E:\\Lab\\data',path:''};
  assert.deepEqual(setupLocation('new','',initial.root,initial,true),{db_mode:'keep'});
  assert.deepEqual(setupLocation('new','','F:\\',initial,true),{workspace_root:'F:\\HPM_Data',use_default_db:true});
  assert.deepEqual(setupLocation('existing','E:\\old.db',initial.root,initial,true),
    {db_mode:'existing',db_path:'E:\\old.db',link_sibling_workspace:true});
  assert.throws(() => setupLocation('existing','E:\\old.db','F:\\',initial,true),/先保存数据目录/);
});

test('历史数据库默认路径跟随根目录，显式的高级位置保留', () => {
  const form = {db_path:'D:\\data\\saea_data.db', work_dir:'F:\\work', magic_runs_dir:'E:\\magic', assistant_docs_dir:''};
  assert.deepEqual(customLocations(form, 'D:\\data'), ['工程副本', 'MAGIC 归档']);
  assert.deepEqual(customLocations(form, 'D:\\HPM_Data'), ['数据库', '工程副本', 'MAGIC 归档']);
});

test('首次引导拒绝意外清空目录，选择原目录的父目录不会触发切换', () => {
  const initial = {mode:'new',root:'D:\\HPM_Data',path:''};
  assert.throws(() => setupLocation('new','',' ',initial,true), /请选择/);
  assert.deepEqual(setupLocation('new','','D:\\',initial,true), {db_mode:'keep'});
  assert.deepEqual(setupLocation('new','','D:\\hpm_data\\',initial,true), {db_mode:'keep'});
});
