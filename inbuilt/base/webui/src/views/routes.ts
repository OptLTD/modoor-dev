import type { RouteRecordRaw } from 'vue-router'
import SchemaView from '@modoor/views/SchemaView'
import ModuleShell from './ModuleShell.vue'
import UsersView from './UsersView.vue'
import RolesView from './RolesView.vue'
import ModulesView from './ModulesView.vue'

/** base：整模块挂到 /mod/base，内部切 users/roles/place/modules。 */
export const baseRoute: RouteRecordRaw = {
  path: '/mod/base',
  component: ModuleShell,
  meta: { module: 'base' },
  redirect: '/mod/base/users',
  children: [
    { path: 'users', name: 'base.users', component: UsersView },
    { path: 'roles', name: 'base.roles', component: RolesView },
    {
      path: 'place',
      name: 'base.place',
      component: SchemaView,
      props: {
        title: '常用地址',
        tabs: [
          { model: 'base.place', label: '使用中', using: 'table' },
          { model: 'base.place', label: '已停用', using: 'disable' },
        ],
      },
    },
    { path: 'modules', name: 'base.modules', component: ModulesView },
  ],
}
